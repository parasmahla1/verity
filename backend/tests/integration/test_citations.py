import pytest
from test_documents import FakeStorage, add_member, api_client, request, workspace
from test_embeddings import FakeProvider
from test_retrieval import (
    Controlled,
    Encoder,
    events,
    index_document,
    make_conversation,
    pdf,
    request_body,
)

from app.embedding.assets import model_directory
from app.services.research.generation import GeneratedAnswer, Generation, PassageQuote

pytestmark = pytest.mark.integration


class QuotingProvider(Controlled):
    async def generate(self, context):
        return Generation(
            GeneratedAnswer(
                status="answered",
                answer="The trial ran for 18 minutes [E1].",
                limitations=[],
                citations=[PassageQuote(evidence_id="E1", quote=self.evidence)],
            ),
            {},
            self.profile(),
        )


def test_citation_resolution_for_stored_quotes_and_historical_sources(settings, database, tmp_path):
    excerpt = "The trial ran for 18 minutes."
    settings = settings.model_copy(update={"embedding_enabled": True})
    model = FakeProvider(model_directory())
    with api_client(settings, database) as client:
        client.app.state.storage = FakeStorage()
        client.app.state.query_encoder = Encoder(model)
        root = workspace(client)
        document = index_document(
            client,
            settings,
            database,
            root,
            pdf(tmp_path / "trial.pdf", excerpt),
            model,
            "Trial.pdf",
        )
        conversation = make_conversation(client, root)
        second = make_conversation(client, root)
        add_member(database, root, "viewer", "viewer")

        def ask(quote):
            client.app.state.llm = QuotingProvider(quote)
            result = events(
                request(client, "POST", conversation + "/messages", json=request_body())
            )
            citation = result["response_completed"]["answer"]["citations"][0]
            assert citation["document_id"] == str(document)
            return f"{conversation}/messages/{citation['message_id']}/citations/E1"

        exact = ask(excerpt)
        response = request(client, "GET", exact)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        item = response.json()
        assert item["quote"] == excerpt
        assert item["excerpt"] is None
        assert item["chunk_text_start"] == 0
        assert item["chunk_text_end"] == len(excerpt)
        assert item["precision"] == "exact_passage"
        assert item["pages"][0]["page_number"] == 1
        assert item["pages"][0]["regions"][0]["mapping_quality"] == "exact"

        assert request(client, "GET", exact, "viewer").status_code == 404
        assert request(client, "GET", exact.replace(conversation, second)).status_code == 404
        assert request(client, "GET", exact.removesuffix("E1") + "E2").status_code == 404
        unavailable_quote = request(client, "GET", ask("The trial ran for 19 minutes.")).json()
        assert unavailable_quote["quote"] is None
        assert unavailable_quote["excerpt"] == excerpt
        assert unavailable_quote["precision"] == "approximate_region"
        assert request(client, "DELETE", f"{root}/documents/{document}").status_code == 204
        assert request(client, "GET", exact).status_code == 404
