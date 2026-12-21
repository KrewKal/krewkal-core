# Recorder test vectors

`vectors.json` lists values with their canonical JSON and their domain-separated hashes
(docs/contracts/recorder.md section 3). Each `expected` hash is `sha256:` and the hex
SHA-256 of `prefix` (a line such as `krewkal.record/1` and a newline) followed by the
canonical JSON.

`tests/recorder/test_recorder_vectors.py` checks the Python implementation against these
values and against a small RFC 8785 (JCS) serializer written independently in the test,
so that a verifier in another language can use a JCS library.
