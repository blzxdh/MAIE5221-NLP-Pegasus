"""Day 4 ranking and URL behavior using fixed, offline records."""

from copy import deepcopy
import unittest

from agent2.ranking import canonical_url, deduplicate_results, rank_results


def result(title="Agent memory", url="https://example.org/article", **extra):
    return {"title": title, "url": url, "snippet": "", **extra}


class CanonicalURLTests(unittest.TestCase):
    def test_removes_only_tracking_fragment_and_default_port(self):
        self.assertEqual(
            canonical_url("HTTPS://EXAMPLE.ORG:443/Article?b=2&utm_source=test&a=1&fbclid=x#part"),
            "https://example.org/Article?b=2&a=1",
        )
        self.assertEqual(canonical_url("http://example.org:80/x?%75tm_medium=a&GCLID=b"), "http://example.org/x")

    def test_preserves_potentially_meaningful_differences(self):
        pairs = [
            ("http://example.org/a", "https://example.org/a"),
            ("https://example.org/a", "https://example.org/a/"),
            ("https://example.org/A", "https://example.org/a"),
            ("https://example.org/a?id=1", "https://example.org/a?id=2"),
            ("https://example.org/a?a=1&b=2", "https://example.org/a?b=2&a=1"),
            ("https://example.org:8443/a", "https://example.org/a"),
            ("https://example.org/a?x=a%20b", "https://example.org/a?x=a+b"),
        ]
        for first, second in pairs:
            with self.subTest(first=first, second=second):
                self.assertNotEqual(canonical_url(first), canonical_url(second))

    def test_invalid_urls(self):
        invalid = [None, 2, "", "example.org", "ftp://example.org/x", "https:///x",
                   "https://u:p@example.org/x", "https://user@example.org", "https://example.org:bad",
                   "https://example.org:65536", "https://example.org:0", "https://example.org/a b",
                   "\nhttps://example.org", "https://exa_mple.org", "https://example..org",
                   "https://-example.org", "https://example.org\\@evil.org", "https://[invalid]/",
                   "https://example.org:", "https://example.org..", "https://[fe80::1%25eth0]/"]
        for url in invalid:
            with self.subTest(url=url):
                self.assertIsNone(canonical_url(url))

    def test_unicode_and_ipv6_hosts(self):
        self.assertEqual(canonical_url("https://例子.测试/研究?主题=记忆#段落"), "https://xn--fsqu00a.xn--0zwm56d/研究?主题=记忆")
        self.assertEqual(canonical_url("https://[2606:4700:4700:0:0:0:0:1111]:443/a"), "https://[2606:4700:4700::1111]/a")


class DeduplicationTests(unittest.TestCase):
    def test_tracking_urls_deduplicate_and_keep_original_evidence(self):
        first = result(url="https://example.org/a?utm_source=search")
        rows = [first, result(url="https://example.org/a#part"), result(url="https://example.org/b")]
        unique, stats = deduplicate_results(rows)
        self.assertEqual(unique, [first, rows[2]])
        self.assertEqual(stats, {"duplicates_removed": 1, "invalid_removed": 0})
        self.assertIsNot(unique[0], first)

    def test_uses_redirect_destination(self):
        rows = [result(url="https://example.org/old", final_url="https://example.org/new"),
                result(url="https://example.org/new?utm_campaign=demo", final_url="https://example.org/new#heading")]
        unique, stats = deduplicate_results(rows)
        self.assertEqual(len(unique), 1)
        self.assertEqual(unique[0]["url"], "https://example.org/old")
        self.assertEqual(stats["duplicates_removed"], 1)

    def test_invalid_rows_are_filtered(self):
        rows = [None, {}, result(title="  "), result(url="file:///tmp/x"), result(snippet=None),
                result(text=123), result(final_url="javascript:alert(1)"), result()]
        unique, stats = deduplicate_results(rows)
        self.assertEqual(unique, [rows[-1]])
        self.assertEqual(stats, {"duplicates_removed": 0, "invalid_removed": 7})


class RankingTests(unittest.TestCase):
    def test_matching_title_and_body_beat_unrelated_source(self):
        rows = [result("Unrelated astronomy", "https://example.org/a", text="stars and planets"),
                result("Agent memory", "https://example.org/b", snippet="agent memory", text="Agent memory research")]
        ranked = rank_results("agent memory", rows)
        self.assertEqual([row["url"] for row in ranked], [rows[1]["url"], rows[0]["url"]])
        self.assertEqual([row["relevance_score"] for row in ranked], [1.0, 0.0])

    def test_field_weights_and_repetition(self):
        rows = [result("Other topic", "https://example.org/a", text="memory " * 30),
                result("Memory", "https://example.org/b"),
                result("Other topic", "https://example.org/c", snippet="memory")]
        ranked = rank_results("memory memory", rows)
        self.assertEqual([row["relevance_score"] for row in ranked], [0.5, 0.3, 0.2])

    def test_chinese_mixed_language_and_casefold(self):
        rows = [result("中文 Python 智能体记忆研究", "https://example.org/a"),
                result("天气预报", "https://example.org/b")]
        ranked = rank_results("PYTHON智能体记忆", rows)
        self.assertGreater(ranked[0]["relevance_score"], ranked[1]["relevance_score"])
        self.assertEqual(ranked[0]["relevance_score"], 0.5)

    def test_stable_ties_top_k_and_no_input_mutation(self):
        rows = [result(url=f"https://example.org/{index}") for index in range(4)]
        original = deepcopy(rows)
        ranked = rank_results("memory", rows, top_k=2)
        self.assertEqual([row["url"] for row in ranked], [rows[0]["url"], rows[1]["url"]])
        self.assertEqual(rows, original)
        self.assertTrue(all(0 <= row["relevance_score"] <= 1 for row in ranked))

    def test_empty_query_and_input(self):
        self.assertEqual(rank_results("test", []), [])
        self.assertEqual(rank_results(" ", [result()])[0]["relevance_score"], 0)

    def test_filters_duplicates_before_top_k(self):
        rows = [result(), result(url="https://example.org/article#part"), result(url="https://example.org/other")]
        self.assertEqual(len(rank_results("memory", rows, top_k=2)), 2)

    def test_invalid_public_arguments(self):
        for top_k in (0, 21, True, 2.5, "2"):
            with self.subTest(top_k=top_k), self.assertRaises(ValueError):
                rank_results("query", [], top_k=top_k)
        with self.assertRaises(ValueError):
            rank_results(None, [])


if __name__ == "__main__":
    unittest.main()
