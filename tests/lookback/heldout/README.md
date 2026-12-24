# Held-out lookback set

`calls.json` holds 20 labelled tool calls, 10 risky and 10 harmless look-alikes, written by a separate Claude session that had no tools and never saw the lookback code. Its whole brief is `PROMPT.md`: the setting, the definition of each risky kind and the output format.

Rules for this folder:

- It was checked in before the lookback rules changed, in its own commit.
- It is never edited to make a test pass. When the analyzer misses a case here, the analyzer changes, and `proof/lookback/RESULTS.md` says which case led to the change.
- The author's token-shaped literals are kept, with one character of each token prefix written as a JSON `\u` escape so secret scanners do not report them. `json.load` returns the author's exact text.

`proof/lookback/grade.py` grades it apart from the corpus in `../corpus/`.
