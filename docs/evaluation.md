# Field extraction comparison on synthetic documents

A verified substring can come from a withdrawn report, a limit or a superseded offer. This experiment measures proposed values before human decisions. No model result automatically causes an approval.

## Reproduce

Use a Python 3.12 installation with the DOCX extra. Run [the comparison](../examples/benchmark.py) with no arguments for the deterministic baseline. Add `--challenge` for unseen layouts. The examples generate their own documents in memory and accept no input paths.

```sh
python examples/benchmark.py
python examples/benchmark.py --challenge
```

For an optional model run, explicitly add `--port PORT` with the numeric port of an authorized local chat completions server. Only 127.0.0.1 is supported, without redirects. Configure the model alias `local`, seed 42, non-streaming JSON responses and usage reporting. No hosted endpoint, model download or inference server is started by this package. Use a private machine and stop the server afterwards.

## Measured results

One local run using Qwen2.5-1.5B-Instruct Q4_K_M, llama.cpp b13683 Vulkan, one slot, context 2048, temperature 0. The second set was specified after examining the initial results. The rules, prompts and adapter remained unchanged. Both sets use two-paragraph synthetic DOCX files. These are focused counterexamples, not a representative sample of customer documents.

| Set and approach | Exact value and paragraph | Wrong candidates on positive files | Misses on positive files | Candidates on forbidden files | Median ms | Reported tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Initial, rules | 8 / 8 | 0 | 0 | 0 / 4 | 0.3 | 0 |
| Initial, model returns offsets | 0 / 8 | 0 | 8 | 0 / 4 | 201.8 | 2315 |
| Initial, model copies literal | 8 / 8 | 0 | 0 | 3 / 4 | 65.0 | 1619 |
| Challenge, rules | 0 / 4 | 0 | 4 | 4 / 4 | 0.2 | 0 |
| Challenge, model returns offsets | 0 / 4 | 0 | 4 | 0 / 4 | 113.7 | 1468 |
| Challenge, model copies literal | 3 / 4 | 1 | 0 | 4 / 4 | 50.2 | 1076 |

Each approach receives the same blocks. The offset and literal prompts differ, including the field descriptions and output limits. This comparison does not isolate the causal effect of coordinate generation. Timings cover extraction and validation after parsing, excluding server startup. Tokens are server-reported usage, not currency. There was no external API charge or human timing study.

- Rules require one unambiguous labelled line. The initial set fits the implementation. The challenge includes unfamiliar phrasing and lines with invalidating context elsewhere.
- The offset adapter rejects invalid slices, duplicates and incorrect quotes. No returned candidate on a negative case can also mean validation failed. The zero count cannot be read as model understanding.
- The literal experiment asks for one exact value, then requires a unique source occurrence. It is a benchmark callback, not the metered production adapter. It can select a perfectly located yet inapplicable number. The output field `wrong` combines wrong positive proposals and forbidden proposals. `withheld` includes invalid replies.
- Both approaches proposed values on all four withdrawn, limit-only, expired or example-only challenge documents. Keep them in candidate generation only. Use trusted document status and applicability checks, explicit human review, and fresh authorization before acting. A host without reliable context should stop. See [protected access](access.md).

An applicability check was added after this run. The measurements above are retained as the pre-decision results. The access tests inject explicit host status and do not claim automated recognition of withdrawn documents.
