"""Locate an OKF computation definition without invoking its runtime or attester."""
from __future__ import annotations

from typing import TYPE_CHECKING

from markdown_it import MarkdownIt

from lokf.schema import _PARAMETER_KINDS

if TYPE_CHECKING:
    from lokf.model import Bundle, Concept


def project_parameters(doc: dict) -> dict:
    """Represent runtime-specific type names as literals alongside the generic Parameter class."""
    if doc.get("type") != "AttestedComputation" or not isinstance(doc.get("parameters"), list):
        return doc
    parameters = []
    for entry in doc["parameters"]:
        if isinstance(entry, dict):
            kind = entry.get("type")
            if isinstance(kind, str) and kind not in _PARAMETER_KINDS:
                entry = {**entry, "type": "Parameter", "additionalType": kind}
        parameters.append(entry)
    return {**doc, "parameters": parameters}


def _inline_computation(body: str) -> str | None:
    tokens = MarkdownIt("commonmark").parse(body)
    section = None
    for i, token in enumerate(tokens):
        if token.type == "heading_open" and token.level == 0:
            level = int(token.tag[1:])
            if section is not None and level <= section:
                break
            if section is None and token.markup.startswith("#") and tokens[i + 1].content == "Computation":
                section = level
        elif section is not None and token.type == "fence":
            return token.content
    return None


def describe_computation(bundle: Bundle, concept: Concept) -> dict | None:
    """Describe the local definition and its eligibility for a future attestation (OKF §10).

    A declared file takes precedence over every body fence. An unresolved file
    leaves the definition unavailable. A successful run is a separate runtime event.
    """
    from lokf.paths import local_path

    if concept.type != "AttestedComputation":
        return None
    data = concept.data
    definition = None
    reference = data.get("computation")
    if reference:
        path = local_path(bundle, concept, reference) if isinstance(reference, str) else None
        if path is not None and path.is_file():
            definition = {"file": reference}
    else:
        code = _inline_computation(concept.body)
        if code is not None:
            definition = {"inline": code}

    runtime = data.get("runtime")
    attester = data.get("attester")
    resource = attester.get("resource") if isinstance(attester, dict) else None
    attestable = bool(definition and isinstance(runtime, str) and runtime.strip()
                      and isinstance(resource, str) and resource.strip())
    return {"definition": definition, "attestable": attestable}
