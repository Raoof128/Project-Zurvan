# Decision conflict candidates

Run `zurvan project decisions-conflicts` to identify decisions on similar topics across different projects.

The comparison lowercases each title and extracts its unique words. It divides the number of shared words by the total number of distinct words in both titles. Pairs scoring at least 0.4 are flagged for review. A difference in status changes the explanation. Matching statuses can still produce a candidate.

Read both decisions, dates and project constraints before concluding that the policies conflict.
