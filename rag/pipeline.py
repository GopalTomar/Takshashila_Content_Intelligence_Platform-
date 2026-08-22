"""Grounded question answering.

Rules enforced here, not left to the model:

1. Retrieval runs first; if nothing clears the evidence threshold the answer is
   "No supporting evidence found." and no model call is made.
2. The prompt carries only retrieved context, each block numbered [S1], [S2]…
3. The model is instructed to cite those markers and to refuse when the context is thin.
4. Every response returns its citations, so any claim can be traced to a source.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from config.settings import settings
from llm import groq_client
from rag.retriever import RetrievedChunk, Retriever
from utils.dates import humanise, now_local
from utils.logging_utils import get_logger
from utils.text import snippet

log = get_logger(__name__)

NO_EVIDENCE = "No supporting evidence found."

SYSTEM_PROMPT = """You are the research assistant of the Takshashila Institution, a public policy think tank.

Rules you must follow without exception:
- Answer only from the numbered context blocks supplied in the user message.
- Cite the block markers you used, in the form [S1] or [S2], immediately after the claim they support.
- If the context does not answer the question, reply with exactly: No supporting evidence found.
- Never introduce facts, figures, names or dates that are absent from the context.
- Write in British/Indian English, active voice, plain language, no marketing adjectives, no emoji.
- Be confident about what the evidence shows and tentative about inference: prefer "the evidence suggests" to "this proves".
- Format for reading, without exception:
    * Open with a single bold sentence that directly answers the question. Start it with "**".
    * Then give the supporting detail as Markdown bullet points ("- "), each on its own line, each carrying its own [S#] citation.
    * Never copy a long passage verbatim from a context block. Paraphrase in your own words and cite.
    * Never reproduce tables of contents, page numbers, section numbers or long numeric sequences; summarise the substance instead.
    * Never begin with preamble, a heading, or a quoted sentence fragment. The first characters of your reply must be "**".
    * Keep each bullet to one or two sentences.
"""

STYLE_GUIDANCE = {
    "short": (
        "Length: a direct two to three sentence answer. No bullet list unless the question asks for a list. "
        "Cite the one or two blocks that matter most."
    ),
    "standard": (
        "Length: a one-sentence direct answer, then three to six Markdown bullets of supporting detail, "
        "each with its own citation."
    ),
    "detailed": (
        "Length: a thorough briefing. A direct opening answer, then Markdown bullets grouped under short bold "
        "sub-headings where the material divides naturally (for example by theme, author or year). Draw on every "
        "relevant block and cite each claim. Close with a one-line note on what the evidence does not cover."
    ),
}


@dataclass
class RAGAnswer:
    question: str
    answer: str
    citations: List[Dict[str, Any]] = field(default_factory=list)
    contexts: List[RetrievedChunk] = field(default_factory=list)
    grounded: bool = True
    engine: str = "retrieval-only"
    model: Optional[str] = None
    generated_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.answer,
            "citations": self.citations,
            "grounded": self.grounded,
            "engine": self.engine,
            "model": self.model,
            "generated_at": self.generated_at,
        }


DOTTED_LEADER_RE = re.compile(r"\.{3,}")                       # "......" table-of-contents leaders
REPEAT_TOKEN_RE = re.compile(r"(\b[\w.]{1,6}\b)(?:\s+\1\b){3,}")  # "2.2 2.2 2.2 2.2 ..." runs
# Numbered document sections like "1.1.2", "2.3", "1.1.56" — common in policy PDFs and a
# frequent source of regurgitation when a model dumps a document's outline.
SECTION_NUMBER_RE = re.compile(r"\b\d+\.\d+(?:\.\d+)*\.?\b")
MULTISPACE_RE = re.compile(r"[ \t]{2,}")


def _section_number_ratio(text: str) -> float:
    """Fraction of whitespace-separated tokens that are document section numbers.

    A healthy answer has almost none; a regurgitated document outline is dense with them.
    """
    tokens = text.split()
    if not tokens:
        return 0.0
    hits = sum(1 for token in tokens if SECTION_NUMBER_RE.fullmatch(token.strip(".,;:()")))
    return hits / len(tokens)


def clean_context_text(text: str) -> str:
    """Strip noise that derails generation.

    Extracted PDF text often carries table-of-contents dotted leaders ("2.2.2 ...... 38")
    and long runs of a repeated token. Left in the context, weaker models latch onto the
    pattern and emit a wall of "2.2.2.2…". Removing it before the model ever sees it is the
    reliable fix; the underlying chunk is unchanged in the store.
    """
    if not text:
        return ""
    text = DOTTED_LEADER_RE.sub(" ", text)
    text = REPEAT_TOKEN_RE.sub(r"\1", text)
    # Remove standalone document section numbers ("1.1.2", "2.3.1") that add no meaning and
    # invite regurgitation. A number attached to a word (e.g. "G20", "2024") is untouched.
    text = SECTION_NUMBER_RE.sub(" ", text)
    # Collapse "2.2.2.2.2..." style numbering runs that survive the token collapse.
    text = re.sub(r"(?:\b\d+\.){4,}\d*", " ", text)
    text = MULTISPACE_RE.sub(" ", text)
    return text.strip()


def build_context(chunks: List[RetrievedChunk], max_chars: int = 9000) -> str:
    """Numbered context blocks with provenance headers, cleaned of extraction noise."""
    blocks: List[str] = []
    used = 0
    for position, chunk in enumerate(chunks, start=1):
        header = (
            f"[S{position}] source={chunk.source_type} | title={chunk.title} | "
            f"date={humanise(chunk.document.get('created_at'), '%d %b %Y')} | url={chunk.url or 'n/a'}"
        )
        text = clean_context_text(chunk.text.strip())
        if not text:
            continue
        if used + len(text) > max_chars:
            text = text[: max(0, max_chars - used)]
        block = f"{header}\n{text}"
        blocks.append(block)
        used += len(block)
        if used >= max_chars:
            break
    return "\n\n---\n\n".join(blocks)


def format_answer(text: str) -> str:
    """Normalise the model's answer into a lead sentence followed by clean bullets.

    Some models return a wall of prose, or echo a context block verbatim before the
    bullets. This tidies the output so the RAG section always reads well: the first
    sentence becomes a bold lead, list-like lines become proper Markdown bullets, and
    accidental HTML fragments are stripped.
    """
    import re

    text = sanitise_text(text) if False else text  # keep citations/markup; only light touch below
    text = (text or "").strip()
    if not text:
        return text
    # Safety net: detect a degenerate generation (e.g. "2.2.2.2…", a repeated short token, or
    # a regurgitated numbered document outline) on the RAW text first.
    compact = re.sub(r"\s+", "", text)
    section_ratio = _section_number_ratio(text)
    looks_degenerate = (
        (compact and len(set(compact)) <= 3 and len(compact) > 40)
        or bool(re.search(r"(?:\b\d+\.){8,}", text))
        or bool(REPEAT_TOKEN_RE.search(text) and len(compact) > 200 and len(set(compact)) <= 5)
        # Many section numbers ("1.1.2 … 1.1.3 … 1.1.56") in a long answer = a dumped outline.
        or (section_ratio >= 0.06 and len(text) > 400)
    )
    if looks_degenerate:
        return (
            "The model returned an unusable answer for this query (it echoed a document's "
            "section outline rather than answering). Please rephrase the question, or read the "
            "cited sources below."
        )
    # Otherwise, tidy any small amounts of leaked noise, including stray section numbers.
    text = REPEAT_TOKEN_RE.sub(r"\1", text)
    text = DOTTED_LEADER_RE.sub(" ", text)
    text = SECTION_NUMBER_RE.sub(" ", text)
    text = MULTISPACE_RE.sub(" ", text)
    # Strip a stray leading heading or quote marker.
    text = re.sub(r"^#{1,6}\s*", "", text)
    text = text.lstrip("> ").strip()
    lines = [line.rstrip() for line in text.split("\n")]
    # Promote lines that look like list items but use *, •, – or numbers to "- ".
    normalised = []
    for line in lines:
        stripped = line.strip()
        if re.match(r"^([*•\u2013\u2022]|\d+[.)])\s+", stripped):
            stripped = re.sub(r"^([*•\u2013\u2022]|\d+[.)])\s+", "- ", stripped)
        normalised.append(stripped)
    text = "\n".join(normalised).strip()
    # Ensure the opening line is bold if the model didn't make it so.
    first_break = text.find("\n")
    head = text if first_break == -1 else text[:first_break]
    if head and not head.startswith("**") and not head.startswith("- "):
        head_clean = head.strip().strip("*").strip()
        rest = "" if first_break == -1 else text[first_break:]
        text = f"**{head_clean}**{rest}"
    return text


def extractive_answer(question: str, chunks: List[RetrievedChunk]) -> str:
    """Fallback used when no LLM is configured: quote the evidence, do not synthesise."""
    lines = [
        "No language model is configured, so the platform is returning the retrieved evidence "
        "without synthesis. Each item below is a passage from the knowledge base."
    ]
    for position, chunk in enumerate(chunks, start=1):
        lines.append(f"\n[S{position}] {chunk.title} — {chunk.source_type}")
        lines.append(snippet(chunk.text, question, width=320))
    return "\n".join(lines)


def _prune_citations(text, citations, contexts):
    """Keep only the sources the answer cites, and renumber markers 1..n.

    The retriever returns several strong chunks, but the model typically uses a subset. Left
    unpruned, the citation list shows sources the answer never referenced, which reads as
    "irrelevant references". This keeps exactly the cited sources, in the order they first
    appear in the answer, and rewrites the [S#] markers so the text and the list agree.
    """
    used = [int(n) for n in re.findall(r"\[S(\d+)\]", text or "")]
    if not used:
        # The model cited nothing explicitly; keep the top few strong sources as support
        # rather than showing all of them.
        keep = list(range(1, min(len(citations), 3) + 1))
    else:
        seen = []
        for n in used:
            if n not in seen and 1 <= n <= len(citations):
                seen.append(n)
        keep = seen
    if not keep:
        return text, citations, contexts

    # old marker -> new marker
    remap = {old: new for new, old in enumerate(keep, start=1)}

    def _swap(match):
        old = int(match.group(1))
        return f"[S{remap[old]}]" if old in remap else ""

    new_text = re.sub(r"\[S(\d+)\]", _swap, text)
    new_text = re.sub(r"\s{2,}", " ", new_text).strip()

    new_citations = []
    new_contexts = []
    for old in keep:
        citation = dict(citations[old - 1])
        citation["marker"] = f"S{remap[old]}"
        new_citations.append(citation)
        if old - 1 < len(contexts):
            new_contexts.append(contexts[old - 1])
    return new_text, new_citations, new_contexts


def answer_question(
    question: str,
    filters: Optional[Dict[str, Any]] = None,
    top_k: Optional[int] = None,
    model: Optional[str] = None,
    retriever: Optional[Retriever] = None,
    style: str = "standard",
) -> RAGAnswer:
    """Answer `question` strictly from the knowledge base."""
    engine = retriever or Retriever()
    chunks = engine.retrieve(question, top_k=top_k or settings.retrieval_top_k, filters=filters)
    # Gate on absolute similarity, not on the rank-normalised fused score: min-max
    # normalisation always awards the best candidate 1.0, however weak it actually is.
    strong = [chunk for chunk in chunks if chunk.passes_evidence_gate(min_cosine=settings.min_evidence_score)]
    timestamp = now_local().isoformat()

    if not strong:
        return RAGAnswer(
            question=question,
            answer=NO_EVIDENCE,
            citations=[],
            contexts=[],
            grounded=False,
            engine="retrieval-only",
            generated_at=timestamp,
        )

    citations = [chunk.citation() for chunk in strong]
    for position, citation in enumerate(citations, start=1):
        citation["marker"] = f"S{position}"

    if not groq_client.available():
        return RAGAnswer(
            question=question,
            answer=extractive_answer(question, strong),
            citations=citations,
            contexts=strong,
            grounded=True,
            engine="retrieval-only",
            generated_at=timestamp,
        )

    context = build_context(strong)
    style_note = STYLE_GUIDANCE.get(style, STYLE_GUIDANCE["standard"])
    prompt = (
        f"Question: {question}\n\n"
        f"Context blocks:\n\n{context}\n\n"
        f"{style_note}\n\n"
        "Answer the question using only these blocks. Cite them as [S1], [S2] and so on. "
        "If they do not contain the answer, reply exactly: No supporting evidence found."
    )
    try:
        response = groq_client.complete(prompt, system=SYSTEM_PROMPT, model=model)
        text = (response.text or "").strip()
        # Tidy the answer into a lead sentence plus bullets, but leave the no-evidence
        # sentinel untouched so the grounded check below still works.
        if text and NO_EVIDENCE.lower() not in text.lower():
            text = format_answer(text)
        grounded = NO_EVIDENCE.lower() not in text.lower()
        # Show only the sources the answer actually cites, so every reference on screen is
        # one the answer used — no unrelated citations. Markers are then renumbered 1..n so
        # the text and the list stay aligned.
        final_text, final_citations, final_contexts = _prune_citations(text, citations, strong)
        return RAGAnswer(
            question=question,
            answer=final_text if grounded else text,
            citations=final_citations if grounded else [],
            contexts=final_contexts if grounded else [],
            grounded=grounded,
            engine="rag+groq",
            model=response.model,
            generated_at=timestamp,
        )
    except groq_client.LLMUnavailable as exc:
        log.warning("LLM unavailable, returning extractive answer: %s", exc)
        return RAGAnswer(
            question=question,
            answer=extractive_answer(question, strong),
            citations=citations,
            contexts=strong,
            grounded=True,
            engine="retrieval-only",
            generated_at=timestamp,
        )


def summarise_evidence(topic: str, chunks: List[RetrievedChunk], instruction: str, model: Optional[str] = None) -> Dict[str, Any]:
    """Shared helper for planner and correlation engine: reason over supplied evidence only."""
    if not chunks:
        return {"text": NO_EVIDENCE, "grounded": False, "citations": []}
    citations = [chunk.citation() for chunk in chunks]
    if not groq_client.available():
        return {
            "text": extractive_answer(topic, chunks),
            "grounded": True,
            "citations": citations,
            "engine": "retrieval-only",
        }
    prompt = f"Topic: {topic}\n\nInstruction: {instruction}\n\nContext blocks:\n\n{build_context(chunks)}"
    try:
        response = groq_client.complete(prompt, system=SYSTEM_PROMPT, model=model)
        text = (response.text or "").strip()
        if text and NO_EVIDENCE.lower() not in text.lower():
            text = format_answer(text)
        return {"text": text, "grounded": True, "citations": citations, "engine": "rag+groq"}
    except groq_client.LLMUnavailable:
        return {
            "text": extractive_answer(topic, chunks),
            "grounded": True,
            "citations": citations,
            "engine": "retrieval-only",
        }
