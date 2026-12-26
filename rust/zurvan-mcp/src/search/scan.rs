//! Optional macOS single-flight for simultaneous identical hybrid scans.
//! Every client independently opens the store, pins the vector lease and
//! embeds. Only row numbers and scores from an in-progress scan can cross
//! the socket. Visibility, refill, hydration and response stamps stay local.
use crate::config::Config;
use crate::store::IndexMeta;
use crate::vectors::{Ranked, VectorCache, KEYWORD_WEIGHT};
use sha2::{Digest, Sha256};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{FileTypeExt, MetadataExt, OpenOptionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::sync::mpsc;
use std::time::{Duration, Instant};

type Tag = [u8; 32];
const MAX_LIMIT: usize = 50;
const MAX_PEERS: usize = 64;
const WAIT: Duration = Duration::from_secs(2);
const TICK: Duration = Duration::from_millis(1);

/// A detached sender owns the listener during scoring. Closing the channel
/// without a packet (error or panic) also closes every waiting connection.
pub(super) enum Work {
    Local,
    Leader(mpsc::Sender<Vec<u8>>),
    Joined(Vec<Ranked>),
}

pub(super) fn start(
    cfg: &Config,
    meta: &IndexMeta,
    cache: &VectorCache,
    query: &str,
    qv: &[f32],
    limit: usize,
) -> Work {
    if !super::join_requested()
        || cfg.cache_dir != cfg.root.join("data/cache")
        || cfg
            .root
            .components()
            .any(|c| matches!(c.as_os_str().to_str(), Some("wiki" | "raw")))
        || !(1..=MAX_LIMIT).contains(&limit)
        || cache.rows() < limit
        || cache.dim() != qv.len()
        || meta.built_from_revision.is_none()
        || meta
            .built_from_manifest
            .as_deref()
            .is_none_or(str::is_empty)
        || cfg.search_db != cfg.root.join("data/search.sqlite")
    {
        return Work::Local;
    }
    let Ok(identity) = cache.leased_identity() else {
        return Work::Local;
    };
    let Ok(encoded) = serde_json::to_vec(meta) else {
        return Work::Local;
    };
    let mut h = Sha256::new();
    for bytes in [
        b"zurvan-exact-v1".as_slice(),
        cfg.root.as_os_str().as_encoded_bytes(),
        &encoded,
        cache.key().as_bytes(),
        &identity,
        query.as_bytes(),
    ] {
        h.update(bytes.len().to_le_bytes());
        h.update(bytes);
    }
    h.update(limit.to_le_bytes());
    for value in qv {
        h.update(value.to_le_bytes());
    }
    let tag = h.finalize().into();
    let _timing = super::stage("scan_rendezvous");
    enter(&cfg.cache_dir, tag, limit, cache).unwrap_or(Work::Local)
}

/// The configured directory is an explicit per-user trust boundary. Never
/// create it, follow aliases, or touch files outside a private directory.
fn owner() -> u32 {
    // SAFETY: geteuid has no arguments or memory requirements.
    unsafe { libc::geteuid() }
}

fn private_dir(path: &Path) -> bool {
    path.is_absolute()
        && fs::canonicalize(path).is_ok_and(|p| p == path)
        && fs::symlink_metadata(path)
            .is_ok_and(|m| m.is_dir() && m.uid() == owner() && m.mode() & 0o777 == 0o700)
}

fn executable(pid: i32) -> Option<Vec<u8>> {
    let mut path = vec![0u8; 4096];
    // SAFETY: proc_pidpath writes at most the supplied buffer length.
    let len = unsafe { libc::proc_pidpath(pid, path.as_mut_ptr().cast(), path.len() as u32) };
    if len <= 0 || len as usize >= path.len() {
        return None;
    }
    path.truncate(len as usize);
    Some(path)
}

fn authorized(s: &UnixStream) -> bool {
    let mut uid = 0;
    let mut gid = 0;
    let mut pid: libc::pid_t = 0;
    let mut size = size_of_val(&pid) as libc::socklen_t;
    // SAFETY: both APIs borrow a connected descriptor and write to
    // initialized, correctly sized out-parameters for the duration of each call.
    let valid = unsafe {
        libc::getpeereid(s.as_raw_fd(), &mut uid, &mut gid) == 0
            && uid == owner()
            && libc::getsockopt(
                s.as_raw_fd(),
                libc::SOL_LOCAL,
                libc::LOCAL_PEERPID,
                (&mut pid as *mut libc::pid_t).cast(),
                &mut size,
            ) == 0
    };
    valid
        && size as usize == size_of_val(&pid)
        && pid > 0
        && executable(pid).is_some_and(|p| Some(p) == executable(std::process::id() as i32))
}

struct Listener {
    socket: UnixListener,
    path: PathBuf,
    ino: u64,
    _lock: File,
}
impl Drop for Listener {
    fn drop(&mut self) {
        if fs::symlink_metadata(&self.path)
            .is_ok_and(|m| m.file_type().is_socket() && m.ino() == self.ino && m.uid() == owner())
        {
            let _ = fs::remove_file(&self.path);
        }
    }
}

fn enter(dir: &Path, tag: Tag, limit: usize, cache: &VectorCache) -> io::Result<Work> {
    if !private_dir(dir) {
        return Ok(Work::Local);
    }
    let path = dir.join("zv-scan-v1.sock");
    if path.as_os_str().as_encoded_bytes().len() >= 104 {
        return Ok(Work::Local);
    }
    // The lock inode is permanent, empty and private. A crash releases it.
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(dir.join("zv-scan-v1.lock"))?;
    let m = lock.metadata()?;
    if !m.is_file()
        || m.uid() != owner()
        || m.nlink() != 1
        || m.mode() & 0o777 != 0o600
        || m.len() != 0
    {
        return Ok(Work::Local);
    }
    match lock.try_lock() {
        Ok(()) => {}
        Err(std::fs::TryLockError::WouldBlock) => {
            let _timing = super::stage("scan_wait");
            return follow(&path, tag, limit, cache);
        }
        Err(std::fs::TryLockError::Error(e)) => return Err(e),
    }
    match fs::symlink_metadata(&path) {
        Ok(m)
            if m.file_type().is_socket()
                && m.uid() == owner()
                && m.nlink() == 1
                && m.mode() & 0o777 == 0o600 =>
        {
            // A live or ambiguous endpoint is never ours to replace. A dead
            // listener may have left a socket after a crash.
            if !matches!(connect(&path), Err(e) if e.kind() == io::ErrorKind::ConnectionRefused) {
                return Ok(Work::Local);
            }
            let now = fs::symlink_metadata(&path)?;
            if now.dev() != m.dev() || now.ino() != m.ino() || !now.file_type().is_socket() {
                return Ok(Work::Local);
            }
            fs::remove_file(&path)?
        }
        Ok(_) => return Ok(Work::Local),
        Err(e) if e.kind() == io::ErrorKind::NotFound => {}
        Err(e) => return Err(e),
    }
    let socket = UnixListener::bind(&path)?;
    let ino = fs::symlink_metadata(&path)?.ino();
    let listener = Listener {
        socket,
        path,
        ino,
        _lock: lock,
    };
    let name = std::ffi::CString::new(listener.path.as_os_str().as_encoded_bytes())?;
    // SAFETY: the nul-terminated, absolute path is valid throughout this call.
    // Do not follow a link if the socket name has been replaced.
    if unsafe {
        libc::fchmodat(
            libc::AT_FDCWD,
            name.as_ptr(),
            0o600,
            libc::AT_SYMLINK_NOFOLLOW,
        )
    } != 0
    {
        return Err(io::Error::last_os_error());
    }
    let m = fs::symlink_metadata(&listener.path)?;
    if !m.file_type().is_socket()
        || m.ino() != ino
        || m.uid() != owner()
        || m.mode() & 0o777 != 0o600
    {
        return Ok(Work::Local);
    }
    listener.socket.set_nonblocking(true)?;
    let (tx, rx) = mpsc::channel();
    std::thread::Builder::new()
        .name("scan-join".into())
        .spawn(move || serve(listener, tag, rx))?;
    Ok(Work::Leader(tx))
}

fn serve(listener: Listener, tag: Tag, rx: mpsc::Receiver<Vec<u8>>) {
    let mut waiting = Vec::new();
    let end = Instant::now() + WAIT;
    let mut admitted = 0;
    let packet = loop {
        if Instant::now() >= end {
            return;
        }
        // Bound the accept loop even if unrelated callers keep arriving.
        for _ in 0..8 {
            if admitted >= MAX_PEERS {
                break;
            }
            let Ok((mut peer, _)) = listener.socket.accept() else {
                break;
            };
            admitted += 1;
            let mut got = [0; 32];
            let deadline = end.min(Instant::now() + Duration::from_millis(8));
            if peer.set_nonblocking(true).is_ok()
                && authorized(&peer)
                && read_until(&mut peer, &mut got, deadline).is_ok()
                && got == tag
            {
                waiting.push(peer);
            }
        }
        match rx.recv_timeout(TICK) {
            Ok(v) => break v,
            Err(mpsc::RecvTimeoutError::Timeout) => continue,
            Err(mpsc::RecvTimeoutError::Disconnected) => return,
        }
    };
    // Retire the endpoint before releasing this round's readers. There is
    // no window in which a later query can fetch a completed ranking.
    drop(listener);
    for mut stream in waiting {
        if stream.set_nonblocking(true).is_ok() {
            let _ = stream.write_all(&packet);
        }
    }
}

fn connect(path: &Path) -> io::Result<UnixStream> {
    // A full listen queue must not hold up an independent local search.
    let socket = socket2::Socket::new(socket2::Domain::UNIX, socket2::Type::STREAM, None)?;
    socket.set_nonblocking(true)?;
    socket.connect(&socket2::SockAddr::unix(path)?)?;
    Ok(std::os::fd::OwnedFd::from(socket).into())
}

fn read_until(s: &mut UnixStream, mut buf: &mut [u8], end: Instant) -> io::Result<()> {
    while !buf.is_empty() {
        if Instant::now() >= end {
            return Err(io::ErrorKind::TimedOut.into());
        }
        match s.read(buf) {
            Ok(0) => return Err(io::ErrorKind::UnexpectedEof.into()),
            Ok(n) => buf = &mut buf[n..],
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => std::thread::sleep(TICK),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
    Ok(())
}

fn follow(path: &Path, tag: Tag, limit: usize, cache: &VectorCache) -> io::Result<Work> {
    let end = Instant::now() + WAIT;
    // The first reader may still be binding its endpoint.
    let mut s = match connect(path) {
        Ok(s) => s,
        Err(e)
            if matches!(
                e.kind(),
                io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused
            ) =>
        {
            std::thread::sleep(TICK);
            connect(path)?
        }
        Err(e) => return Err(e),
    };
    if !authorized(&s) {
        return Ok(Work::Local);
    }
    s.write_all(&tag)?;
    let mut data = vec![0; limit * 20];
    read_until(&mut s, &mut data, end)?;
    Ok(decode(&data, cache)
        .map(Work::Joined)
        .unwrap_or(Work::Local))
}

pub(super) fn encode(rows: &[Ranked]) -> Vec<u8> {
    let mut packet = Vec::with_capacity(rows.len() * 20);
    for r in rows {
        packet.extend(r.row.to_le_bytes());
        packet.extend(r.keyword.to_le_bytes());
        packet.extend(r.semantic.to_le_bytes());
    }
    packet
}

fn decode(data: &[u8], cache: &VectorCache) -> Option<Vec<Ranked>> {
    if data.is_empty() || data.len() > MAX_LIMIT * 20 || !data.len().is_multiple_of(20) {
        return None;
    }
    let mut out = Vec::<Ranked>::new();
    for item in data.chunks_exact(20) {
        let row = u32::from_le_bytes(item[..4].try_into().ok()?);
        let keyword = f64::from_le_bytes(item[4..12].try_into().ok()?);
        let semantic = f64::from_le_bytes(item[12..20].try_into().ok()?);
        let score = KEYWORD_WEIGHT * keyword + (1.0 - KEYWORD_WEIGHT) * semantic;
        if row as usize >= cache.rows()
            || !(0.0..=1.0).contains(&keyword)
            || !(0.0..=1.001).contains(&semantic)
            || out.iter().any(|v| v.row == row)
            || out.last().is_some_and(|prev| {
                prev.score < score
                    || (prev.score == score && cache.chunk_id(prev.row) >= cache.chunk_id(row))
            })
        {
            return None;
        }
        out.push(Ranked {
            row,
            keyword,
            semantic,
            score,
        });
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::super::tests::{cache_for, mock_store};
    use super::*;
    use std::os::unix::fs::{symlink, PermissionsExt};

    fn directory() -> tempfile::TempDir {
        let dir = tempfile::tempdir_in("/private/tmp").unwrap();
        fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o700)).unwrap();
        dir
    }

    fn row(id: u32, score: f64) -> Ranked {
        Ranked {
            row: id,
            score,
            keyword: score,
            semantic: score,
        }
    }

    #[test]
    fn checks_full_frame_before_using_scores() {
        let (_store, cfg) = mock_store();
        let cache = cache_for(&cfg);
        let bytes = encode(&[row(1, 0.75), row(2, 0.25)]);
        let got = decode(&bytes, &cache).unwrap();
        assert_eq!(encode(&got), bytes);
        assert!(decode(&[], &cache).is_none());
        assert!(decode(&bytes[..39], &cache).is_none());
        for bad in [
            row(0, 0.75),
            row(1, 0.2),
            row(2, f64::NAN),
            row(2, 1.5),
            row(2, 0.9),
            row(u32::MAX, 0.1),
        ] {
            assert!(decode(&encode(&[row(1, 0.75), bad]), &cache).is_none());
        }
    }

    #[test]
    fn fragmented_tags_and_stalled_peer_are_bounded() {
        let (mut reader, mut sender) = UnixStream::pair().unwrap();
        reader.set_nonblocking(true).unwrap();
        sender.write_all(&[1; 8]).unwrap();
        let thread = std::thread::spawn(move || {
            std::thread::sleep(TICK);
            sender.write_all(&[1; 24]).unwrap();
            sender
        });
        let mut bytes = [0; 32];
        read_until(&mut reader, &mut bytes, Instant::now() + WAIT).unwrap();
        assert_eq!(bytes, [1; 32]);
        let _keep = thread.join().unwrap();
        assert_eq!(
            read_until(&mut reader, &mut bytes, Instant::now() + TICK)
                .unwrap_err()
                .kind(),
            io::ErrorKind::TimedOut
        );
    }

    #[test]
    fn avoids_unsafe_directories_links_and_active_sockets() {
        let (_store, cfg) = mock_store();
        let cache = cache_for(&cfg);
        let dir = directory();
        let root = dir.path();
        let lock = root.join("zv-scan-v1.lock");
        let socket = root.join("zv-scan-v1.sock");
        let target = root.join("target");
        let run = || enter(root, [1; 32], 1, &cache);
        fs::set_permissions(root, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(matches!(run(), Ok(Work::Local)));
        assert!(!lock.exists());
        fs::set_permissions(root, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(&target, "untouched").unwrap();
        symlink(&target, &lock).unwrap();
        assert!(run().is_err());
        fs::remove_file(&lock).unwrap();
        symlink(&target, &socket).unwrap();
        assert!(matches!(run(), Ok(Work::Local)));
        assert!(socket.is_symlink());
        assert_eq!(fs::read_to_string(&target).unwrap(), "untouched");
        fs::remove_file(&socket).unwrap();
        let live = UnixListener::bind(&socket).unwrap();
        fs::set_permissions(&socket, fs::Permissions::from_mode(0o600)).unwrap();
        assert!(matches!(run(), Ok(Work::Local)));
        assert!(socket.exists());
        drop(live);
        // A process killed before cleanup leaves this same dead socket.
        assert!(matches!(run(), Ok(Work::Leader(_))));
    }

    #[test]
    fn only_matching_live_peers_receive_a_selection() {
        let (_store, cfg) = mock_store();
        let cache = cache_for(&cfg);
        let dir = directory();
        let root = dir.path();
        let Work::Leader(tx) = enter(root, [1; 32], 1, &cache).unwrap() else {
            panic!("listener failed")
        };
        let socket = root.join("zv-scan-v1.sock");
        assert!(matches!(
            enter(root, [2; 32], 1, &cache),
            Err(_) | Ok(Work::Local)
        ));
        let mut same = connect(&socket).unwrap();
        assert!(authorized(&same));
        same.write_all(&[1; 32]).unwrap();
        let packet = encode(&[row(1, 0.5)]);
        let mut reply = [0; 20];
        // A nonmatching reader queued behind this one proves the matching
        // tag has been processed before the leader finishes.
        assert!(matches!(
            enter(root, [3; 32], 1, &cache),
            Err(_) | Ok(Work::Local)
        ));
        tx.send(packet.clone()).unwrap();
        read_until(&mut same, &mut reply, Instant::now() + WAIT).unwrap();
        assert_eq!(reply.as_slice(), packet);
        assert!(!socket.exists());
        assert_eq!(fs::metadata(root.join("zv-scan-v1.lock")).unwrap().len(), 0);
    }
}
