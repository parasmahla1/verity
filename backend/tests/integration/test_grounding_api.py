from uuid import UUID

import pytest
from sqlalchemy.orm import Session
from test_documents import FakeStorage, add_member, api_client, request, workspace
from test_embeddings import FakeProvider
from test_grounding import FixedNLI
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
from app.models.research import VerificationRun
from app.services.research.drafts import Draft, DraftClaim
from app.services.research.generation import Generation, PassageQuote
from app.verification.model import LocalNLI

pytestmark = pytest.mark.integration


class DraftProvider(Controlled):
    def __init__(self, text, citation=None, *, include_unsupported=False):
        super().__init__()
        self.text = text
        self.quote_text = citation
        self.include_unsupported = include_unsupported

    async def generate_draft(self, context, max_claims):
        self.requests.append(context)
        assert max_claims > 0
        if self.quote_text:
            evidence = next(
                entry.evidence_id
                for entry in context.selections
                if entry.evidence_id and self.quote_text in entry.source.text
            )
            cites = [PassageQuote(evidence_id=evidence, quote=self.quote_text)]
        else:
            evidence = "E1"
            cites = []
        claims = [DraftClaim(text=self.text, evidence_ids=[evidence], supporting_quotes=cites)]
        if self.include_unsupported:
            claims.append(DraftClaim(text="The reactor overheated.", evidence_ids=[evidence]))
        return Generation(Draft(status="answered", claims=claims), {}, self.profile())


def test_pdf_to_verified_publication_and_scoped_trace(settings, database, tmp_path):
    settings = settings.model_copy(update={"embedding_enabled": True})
    model = FakeProvider(model_directory())
    with api_client(settings, database) as api:
        api.app.state.storage = FakeStorage()
        api.app.state.query_encoder = Encoder(model)
        api.app.state.verifier.model = FixedNLI(
            lambda pair: "entailment" if pair.hypothesis in pair.premises[0] else "neutral"
        )
        first = "Finch achieved 92% accuracy on Delta."
        second = "Finch achieved 84% accuracy on Delta."
        root = workspace(api)
        foreign = workspace(api, "foreign")
        one = index_document(
            api, settings, database, root, pdf(tmp_path / "first.pdf", first), model, "First.pdf"
        )
        thread = make_conversation(api, root)
        api.app.state.llm = DraftProvider(first, first, include_unsupported=True)
        body = request_body(verification_mode="strict")
        sent = events(request(api, "POST", thread + "/messages", json=body))
        assert list(sent)[-6:] == [
            "verification_started",
            "claims_prepared",
            "evidence_assessment_started",
            "verification_completed",
            "final_answer_prepared",
            "response_completed",
        ]
        item = sent["response_completed"]
        assert all("reactor" not in str(event) for event in sent.values())
        assert item["answer"]["verification"]["status"] == "partially_supported"
        assert [c["document_name"] for c in item["answer"]["citations"]] == ["First.pdf"]
        url = f"{root}/retrieval-runs/{item['run_id']}/verification"
        trace = request(api, "GET", url)
        assert trace.headers["cache-control"] == "private, no-store"
        assert trace.json()["summary"]["supported_count"] == 1
        assert trace.json()["claims"][1]["text"] == "The reactor overheated."
        assert trace.json()["configuration"]["revision"]
        assert request(api, "GET", f"{url}/evidence/E9").status_code == 404
        location = request(api, "GET", f"{url}/evidence/E1").json()
        assert location["precision"] == "exact_passage" and location["pages"][0]["page_number"] == 1
        add_member(database, root, "viewer", "viewer")
        assert request(api, "GET", url, "viewer").status_code == 404
        assert request(api, "GET", url.replace(root, foreign), "foreign").status_code == 404
        assert request(api, "GET", url + "/evidence/E1", "viewer").status_code == 404
        replay = events(request(api, "POST", thread + "/messages", json=body))
        assert replay["request_replayed"]["answer"] == item["answer"]
        assert len(api.app.state.llm.requests) == 1

        two = index_document(
            api, settings, database, root, pdf(tmp_path / "second.pdf", second), model, "Second.pdf"
        )
        api.app.state.llm = DraftProvider(first, first)
        result = events(
            request(
                api, "POST", thread + "/messages", json=request_body(verification_mode="strict")
            )
        )["response_completed"]
        assert result["answer"]["verification"]["status"] == "conflicting_evidence"
        assert {c["document_name"] for c in result["answer"]["citations"]} == {
            "First.pdf",
            "Second.pdf",
        }
        conflict_url = f"{root}/retrieval-runs/{result['run_id']}/verification"
        assert request(api, "DELETE", f"{root}/documents/{two}").status_code == 204
        assert request(api, "GET", conflict_url).status_code == 404
        assert request(api, "GET", url).status_code == 200

        api.app.state.verifier.model = LocalNLI(tmp_path / "missing", 1)
        unavailable = events(
            request(
                api, "POST", thread + "/messages", json=request_body(verification_mode="strict")
            )
        )["response_completed"]["answer"]
        assert unavailable["verification"]["status"] == "verification_unavailable"
        assert unavailable["status"] == "insufficient_evidence"
        assert not unavailable["citations"] and "Finch" not in unavailable["text"]
        assert "missing" not in unavailable["text"]

        standard = events(
            request(
                api, "POST", thread + "/messages", json=request_body(verification_mode="disabled")
            )
        )["response_completed"]
        assert standard["answer"]["verification"] == {"mode": "disabled", "status": "not_verified"}
        assert (
            request(
                api, "GET", f"{root}/retrieval-runs/{standard['run_id']}/verification"
            ).status_code
            == 404
        )
        assert request(api, "DELETE", f"{root}/documents/{one}").status_code == 204
        with Session(database[1]) as db:
            assert db.get(VerificationRun, UUID(item["run_id"])) is None
        assert request(api, "GET", url).status_code == 404
        assert request(api, "DELETE", thread).status_code == 204


@pytest.mark.real_nli
def test_live_gemini_and_local_verifier_on_synthetic_pdf(settings, database, tmp_path):
    import os

    from pydantic import SecretStr

    if not (key := os.getenv("VERITY_LIVE_GEMINI_KEY")):
        pytest.skip("Supply VERITY_LIVE_GEMINI_KEY to run the synthetic external generation test.")
    settings = settings.model_copy(
        update={
            "embedding_enabled": True,
            "gemini_api_key": SecretStr(key),
            "gemini_model": os.getenv("VERITY_LIVE_GEMINI_MODEL") or settings.gemini_model,
        }
    )
    with api_client(settings, database) as api:
        api.app.state.storage = FakeStorage()
        model = api.app.state.query_encoder.engine
        root = workspace(api)
        index_document(
            api,
            settings,
            database,
            root,
            pdf(tmp_path / "calibration.pdf", "The calibration used a copper reference plate."),
            model,
            "Synthetic calibration.pdf",
        )
        thread = make_conversation(api, root)
        response = events(
            request(
                api,
                "POST",
                thread + "/messages",
                json=request_body(
                    verification_mode="strict",
                    question="What material was the calibration reference plate made of?",
                ),
            )
        )
        assert "response_completed" in response, response.get("request_failed", {}).get("code")
        turn = response["response_completed"]
        assert turn["answer"]["verification"]["status"] == "supported"
        assert "copper" in turn["answer"]["text"].lower()
        citation = turn["answer"]["citations"][0]
        link = f"{thread}/messages/{citation['message_id']}/citations/{citation['evidence_id']}"
        assert request(api, "GET", link).json()["pages"][0]["page_number"] == 1
