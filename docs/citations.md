# Citation localisation

The `verity-evidence-v3` Gemini response can include an optional short verbatim quote for each inline evidence ID. The backend validates inline IDs against the context passed to the model. It accepts a quote only when one submitted quote for that ID occurs exactly once in the original retrieved chunk. Missing, altered, duplicate, or repeated quotes fall back to the chunk passage. The API renders fallback text from the canonical chunk.

Migration `0009_citation_quotes` stores nullable, half-open Python Unicode code-point offsets on the existing citation record. Existing rows keep their chunk-level provenance. No quote text or coordinates are copied into the citation table. Frontend highlights consume resolved rectangles and never interpret source offsets as JavaScript UTF-16 indices.

```mermaid
flowchart LR
  A[Inline evidence ID and optional quotation] --> B[Validate against selected chunk]
  B --> C[Map quote offsets through primary source segments]
  C --> D[Read canonical parsed spans and page geometry]
  D --> E[Resolve protected PDF and overlay]
```

| Precision | Conditions |
| --- | --- |
| Exact passage | A unique verified quotation covers complete exact parser spans and every non-whitespace character is source-backed |
| Approximate region | Valid geometry covers only part of the quotation, includes surrounding text, or represents a broader chunk fallback |
| Page only | The source page is verifiable and a reliable rectangle is unavailable |
| Unavailable | The referenced source version or reliable location cannot be resolved |

Separators contribute no geometry. Repeated heading context cannot establish exact localisation. A partial span uses its existing bounding box as an approximate region. The API preserves separate pages and boxes for multi-line and multi-page evidence. It never estimates glyph-level rectangles by interpolating character widths.

`GET /api/v1/workspaces/{workspace_id}/conversations/{conversation_id}/messages/{message_id}/citations/{evidence_id}` checks current membership and conversation ownership, then resolves the immutable candidate and source version referenced by the citation. The original PDF hash must agree with the parsed representation. When reprocessing replaces the previous representation, the existing retention policy invalidates its dependent runs. Document deletion removes access to original bytes and invalidates dependent answers and traces.

Citation reference validation checks which excerpts were supplied. Localisation checks where those excerpts appear. Independent verification of claims and supporting evidence is a separate concern. [PDF viewer](pdf-viewer.md) · [Generation](generation.md)

## Citations from strict verification

For a supporting quotation to retain exact localisation, the verifier must also establish
support from that quotation. If the broader chunk supplies support and the submitted quotation
does not, the citation uses the broader mapping. Technical contradiction links open assessed
sources through the authorised verification route. These use the same geometry resolution
and document access checks as published citations. [Verification traces and evidence links](grounding-verification.md)
