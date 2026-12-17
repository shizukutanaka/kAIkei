
from app.services.knowledge.aggregator import DEFAULT_KEYWORDS, KnowledgeAggregator
from app.services.knowledge.base_source import KnowledgeItem, SearchQuery, finite_float_or_zero
from app.services.knowledge.github_source import GitHubSourceAdapter
from app.services.knowledge.paper_source import PaperSourceAdapter
from app.services.knowledge.qiita_source import QiitaSourceAdapter


class TestKnowledgeAggregator:
    def test_available_sources(self):
        agg = KnowledgeAggregator()
        sources = agg.available_sources
        assert "github" in sources
        assert "qiita" in sources
        assert "zenn" in sources
        assert "paper" in sources

    def test_get_topics(self):
        agg = KnowledgeAggregator()
        topics = agg.get_topics()
        assert len(topics) >= 5
        topic_keys = [t["topic"] for t in topics]
        assert "accounting_ai" in topic_keys
        assert "llm_finance" in topic_keys
        assert "japanese_tax" in topic_keys

    def test_default_keywords(self):
        assert "accounting_ai" in DEFAULT_KEYWORDS
        assert "会計" in DEFAULT_KEYWORDS["accounting_ai"]
        assert "llm_finance" in DEFAULT_KEYWORDS
        assert "LLM" in DEFAULT_KEYWORDS["llm_finance"]


class TestKnowledgeItem:
    def test_creation(self):
        item = KnowledgeItem(
            title="Test Article",
            url="https://example.com/article",
            source="qiita",
            content="This is a test article about accounting AI.",
            summary="Test summary",
            tags=["AI", "accounting"],
            author="test_user",
            relevance_score=0.8,
        )
        assert item.title == "Test Article"
        assert item.source == "qiita"
        assert len(item.tags) == 2
        assert item.relevance_score == 0.8

    def test_default_tags(self):
        item = KnowledgeItem(
            title="Test",
            url="https://example.com",
            source="github",
            content="content",
        )
        assert item.tags == []
        assert item.metadata == {}


class TestSearchQuery:
    def test_creation(self):
        query = SearchQuery(
            keywords=["会計", "AI"],
            domain="accounting",
            language="ja",
            max_results=10,
        )
        assert query.keywords == ["会計", "AI"]
        assert query.domain == "accounting"
        assert query.language == "ja"
        assert query.max_results == 10

    def test_defaults(self):
        query = SearchQuery(keywords=["test"])
        assert query.domain == "accounting"
        assert query.language == "ja"
        assert query.max_results == 10
        assert query.date_from is None


class TestKnowledgeSourceScoreGuard:
    @staticmethod
    def _patch_json_client(monkeypatch, httpx_module, payload):
        class _Response:
            status_code = 200

            @staticmethod
            def json():
                return payload

        class _Client:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def get(self, *args, **kwargs):
                return _Response()

        monkeypatch.setattr(httpx_module, "AsyncClient", _Client)

    @staticmethod
    def _github_repo(name, stars):
        return {
            "full_name": name,
            "html_url": f"https://github.com/{name}",
            "description": "description",
            "topics": [],
            "updated_at": None,
            "owner": {"login": "owner"},
            "stargazers_count": stars,
            "forks_count": 0,
            "language": "Python",
            "license": None,
        }

    async def test_github_null_star_count_keeps_items_and_scores_zero(self, monkeypatch):
        import app.services.knowledge.github_source as github_source

        payload = {
            "items": [
                self._github_repo("example/broken", None),
                self._github_repo("example/valid", 2500),
            ]
        }
        self._patch_json_client(monkeypatch, github_source.httpx, payload)

        items = await GitHubSourceAdapter().search(SearchQuery(keywords=["accounting"]))

        assert [item.title for item in items] == ["example/broken", "example/valid"]
        assert items[0].relevance_score == 0.0
        assert items[1].relevance_score == 2500 / 10000

    @staticmethod
    def _paper(title, citations):
        return {
            "title": title,
            "url": f"https://example.com/{title}",
            "abstract": "abstract",
            "year": 2026,
            "authors": [{"name": "Author"}],
            "citationCount": citations,
            "publicationDate": None,
            "fieldsOfStudy": [],
        }

    async def test_paper_null_citation_count_keeps_items_and_scores_zero(self, monkeypatch):
        import app.services.knowledge.paper_source as paper_source

        payload = {"data": [self._paper("broken", None), self._paper("valid", 25), self._paper("capped", 250)]}
        self._patch_json_client(monkeypatch, paper_source.httpx, payload)

        items = await PaperSourceAdapter().search(SearchQuery(keywords=["accounting"]))

        assert [item.title for item in items] == ["broken", "valid", "capped"]
        assert items[0].relevance_score == 0.0
        assert items[1].relevance_score == 25 / 100
        assert items[2].relevance_score == 1.0

    @staticmethod
    def _qiita_article(title, likes):
        return {
            "title": title,
            "url": f"https://qiita.com/items/{title}",
            "rendered_body": "body",
            "tags": [],
            "created_at": None,
            "user": {"id": "user"},
            "likes_count": likes,
            "stocks_count": 0,
            "comments_count": 0,
        }

    async def test_qiita_null_likes_count_keeps_items_and_scores_zero(self, monkeypatch):
        import app.services.knowledge.qiita_source as qiita_source

        payload = [self._qiita_article("broken", None), self._qiita_article("valid", 25)]
        self._patch_json_client(monkeypatch, qiita_source.httpx, payload)

        items = await QiitaSourceAdapter().search(SearchQuery(keywords=["accounting"]))

        assert [item.title for item in items] == ["broken", "valid"]
        assert items[0].relevance_score == 0.0
        assert items[1].relevance_score == 25 / 100


def test_finite_float_or_zero_rejects_unconvertible_and_nonfinite_values():
    for value in (None, "not-a-number", float("nan"), float("inf"), float("-inf")):
        assert finite_float_or_zero(value) == 0.0


def test_finite_float_or_zero_preserves_convertible_values():
    assert finite_float_or_zero(25) == 25.0
    assert finite_float_or_zero(2.5) == 2.5
    assert finite_float_or_zero("12.5") == 12.5
