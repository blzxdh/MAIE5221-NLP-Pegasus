# Agent2 offline tests

Run from the standalone package directory:

```bash
cd agent2_day1_day2
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

The tests use fake providers and transports; they do not require live web access.

- `test_search.py`: existing v1.0 contract, validation, retries, failures, and search CLI.
- `test_pages.py`: page extraction, truncation, redirects, public-address checks, and HTTP failures.
- `test_ranking.py`: URL comparison, deduplication, English/Chinese relevance, stable ties, and unchanged inputs.
- `test_retrieval.py`: candidate filtering, page failures, post-redirect deduplication, ranking, and v1.1 response contract.

JSON Schema checks require `jsonschema`, included in `requirements-dev.txt`. These tests do not verify CAMEL integration or Agent1 routing. Live attempts and test output are recorded separately in `evidence/`; the older Day 1–2 records remain historical snapshots.

最终离线验证：87 项测试全部通过（含原有 25 项搜索回归测试），完整输出见 [测试日志](../evidence/day3_day4_tests.txt)。
