# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Shared LLM utilities for ECL pipeline cognifiers.

Issue #1074: Extract duplicated parse/build helpers from cognifiers (ARCH-3/4).
Issue #10598: Shared multi-chunk batching helper — pack K chunks into one LLM
call keyed by chunk index, with per-chunk fallback (generalizes #10647).
Issue #17274: all replies are parsed by ``llm_shared.json_utils.extract_json_object``.
Parse policy: the per-chunk extraction call is made once and an unparsable reply raises
(#10645); it is not retried, so a bad reply costs no second model call. The shared retry
loop (``llm_shared.validated_llm``) validates against a schema and asks for a JSON *object*,
while these prompts ask for an array. A batched reply, or one chunk's value in it, that
cannot be used is asked for again with one call per chunk. An unreadable per-chunk entity,
relationship, event or fact reply fails that document's run; the causal extractor logs it
and skips the chunk.

Reply shape (#17274): ``reply_items`` is the one place that says which JSON shapes hold
items. Any other shape follows the rule for a reply that does not parse, so it is never
read as "nothing found".
"""

import json
from typing import Any, Awaitable, Callable, Dict, List, TypeVar, get_args

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from knowledge.pipeline.models.entity import Entity
from llm_shared.admission import AdmissionPriority, is_admission_timeout
from llm_shared.json_utils import extract_json_object
from llm_shared.response_failure import response_failed

logger = get_logger(__name__)

_R = TypeVar("_R")

# Batched extraction packs K chunks into one call, so the response is ~K× larger
# than a single-chunk reply. Scale ``max_tokens`` with the batch size (capped) so
# the batched output isn't truncated mid-response — truncation drops trailing
# chunk indices, which per-chunk fallback then has to recover (#11012).
_BATCH_MAX_TOKENS_PER_CHUNK = env_int("AUTOBOT_COGNIFIER_BATCH_MAX_TOKENS_PER_CHUNK", 1024)
_BATCH_MAX_TOKENS_CAP = env_int("AUTOBOT_COGNIFIER_BATCH_MAX_TOKENS_CAP", 8192)

#: By the text field an item needs: the fields of which an item has one, and an object around a list has none.
_OTHER_ITEM_FIELDS = {
    "name": ("type", "event_type", "temporal_type"),
    "source": ("target",),
    "source_name": ("target_name",),
    "subject": ("predicate",),
}


async def _extract_each(chunks: List[Any], extract_one: Callable[[Any], Awaitable[List[_R]]]) -> List[_R]:
    """Run the per-chunk extractor over every chunk, in order."""
    results: List[_R] = []
    for chunk in chunks:
        results.extend(await extract_one(chunk))
    return results


def parse_or_fallback(content: str, fallback: Any) -> Any:
    """``extract_json_object(content)``, or ``fallback`` with a warning when it is not JSON (#17274)."""
    try:
        return extract_json_object(content)
    except json.JSONDecodeError:
        logger.warning("Could not parse LLM response as JSON")
        return fallback


def _is_bare_item(parsed: Dict[str, Any], lists: List[List[Any]], item_field: str | None) -> bool:
    """Whether an object is one item itself: by its own fields, or because no list in it holds such items."""
    text = parsed.get(item_field) if item_field is not None else None
    if not isinstance(text, str) or not text:
        return False
    if any(parsed.get(field) for field in _OTHER_ITEM_FIELDS.get(item_field or "", ())):
        return True
    return not any(isinstance(entry, dict) and entry.get(item_field) for entries in lists for entry in entries)


def _item_list(parsed: Any, item_field: str | None) -> List[Any]:
    """Return the list a parsed reply stands for, or raise (see ``reply_items``)."""
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict) and not parsed.get("error"):
        if not parsed:
            return []
        lists = [value for value in parsed.values() if isinstance(value, list)]
        if _is_bare_item(parsed, lists, item_field):
            return [parsed]
        if len(lists) == 1:
            return lists[0]
    raise json.JSONDecodeError("reply holds no list of items", "", 0)


def reply_items(parsed: Any, item_field: str | None) -> List[Dict[str, Any]]:
    """Return the items of a parsed reply, in this order of reading.

    A list is itself. An object with a non-empty ``error`` is unreadable. An empty
    object is "nothing found" (a provider that only emits objects answers so). An
    object whose ``item_field`` is a non-empty string is one bare item when it has
    another field of an item (``_OTHER_ITEM_FIELDS``) or when no entry of its lists
    has ``item_field`` too. Any other object with exactly one list value is that list,
    whatever scalar keys sit beside it. Entries that are not objects are dropped
    with a warning, and a non-empty list with no object in it is unreadable.

    Args:
        parsed: The parsed reply.
        item_field: The required text field of an item in the caller's path, or
            None when a bare object is never an item.

    Raises:
        json.JSONDecodeError: For any other shape, so callers treat it like a
            reply that did not parse. The message holds no model text.
    """
    entries = _item_list(parsed, item_field)
    items = [entry for entry in entries if isinstance(entry, dict)]
    if entries and not items:
        raise json.JSONDecodeError("reply list holds no items", "", 0)
    if len(items) < len(entries):
        logger.warning("Dropped %d reply items that are not objects", len(entries) - len(items))
    return items


def literal_prompt_list(literal_type: Any, *, quote: bool = False) -> str:
    """Render a ``Literal[...]``'s allowed values as a ``', '``-joined prompt fragment.

    Derived from the type via ``get_args`` so the prompt's allowed-value list and
    the model can never drift (#11017). ``quote=True`` wraps each value in single
    quotes (fact-type style); the default emits bare values (event/causal style) —
    the flag makes the fact-vs-event/causal quoting difference explicit instead of
    an accidental divergence between per-extractor join expressions (#11045).

    Args:
        literal_type: A ``typing.Literal[...]`` alias whose args are the values.
        quote: Wrap each value in single quotes.

    Returns:
        ``"'a', 'b'"`` when quoted, else ``"a, b"``.
    """
    values = get_args(literal_type)
    if quote:
        return ", ".join(f"'{v}'" for v in values)
    return ", ".join(str(v) for v in values)


def render_prompt_sentinels(template: str, replacements: Dict[str, str]) -> str:
    """Substitute ``%%NAME%%`` sentinels in a ``str.format``-bearing prompt (#11045).

    Extractor prompts embed literal ``{{`` / ``}}`` JSON braces for a later
    ``.format(...)`` call, so the allowed-value list can't be injected with
    ``.format`` without escaping every brace. Sentinels sidestep that: author the
    type list as ``%%NAME%%`` and replace it here at module load.

    Args:
        template: Prompt text containing ``%%NAME%%`` sentinels.
        replacements: Mapping of sentinel name (without the ``%%``) to its value.

    Returns:
        ``template`` with every ``%%NAME%%`` replaced.
    """
    for name, value in replacements.items():
        template = template.replace(f"%%{name}%%", value)
    return template


def build_entity_map(
    entities: List[Entity],
    *,
    include_canonical: bool = True,
) -> Dict[str, Entity]:
    """Build name-to-entity lookup mapping.

    Args:
        entities: Entity list to index.
        include_canonical: Also index by canonical_name (relationship
                          extractor needs this; summarizer does not).

    Returns:
        Mapping of lowercase name -> Entity.
    """
    entity_map: Dict[str, Entity] = {}
    for entity in entities:
        entity_map[entity.name.lower()] = entity
        if include_canonical:
            entity_map[entity.canonical_name] = entity
    return entity_map


def build_indexed_chunk_blocks(contents: List[str], max_chars: int, aux: List[str] | None = None) -> str:
    """Render chunk texts as ``Chunk N:`` blocks for an index-keyed batch prompt.

    Args:
        contents: Per-chunk text, in order.
        max_chars: Truncate each chunk to this many characters (0 = no limit).
        aux: Optional per-chunk auxiliary text (parallel to ``contents``) folded
            into each block before the text — e.g. a chunk-relevant entity list
            for entity-conditioned extraction (#11044).

    Returns:
        Newline-separated ``Chunk i:\\n[<aux>\\n]<text>`` blocks.
    """
    parts = []
    for i, text in enumerate(contents):
        body = text[:max_chars] if max_chars and max_chars > 0 else text
        if aux is not None and aux[i]:
            parts.append(f"Chunk {i}:\n{aux[i]}\n{body}")
        else:
            parts.append(f"Chunk {i}:\n{body}")
    return "\n\n".join(parts)


def parse_indexed_batch_response(content: str, n_chunks: int, item_field: str | None = None) -> Dict[int, List[Any]]:
    """Parse an index-keyed batch response into ``{chunk_index: [raw items]}``.

    Raises ``ValueError`` on a non-object response, one with a non-empty ``error``
    or one whose keys are disjoint from the chunk indices, so the caller can fall
    back to per-chunk extraction (mirrors ``FactExtractor._extract_batched``
    #10647). Each value is read by ``reply_items``.

    Indices whose key is **absent** from the response, or whose value
    ``reply_items`` cannot read, are OMITTED from the result (distinct from a
    present-but-empty ``[]``), so the caller can recover only those chunks via
    per-chunk fallback -- a partial or truncated batch response no longer
    silently yields zero items for the missing chunks (#11012).
    """
    parsed = extract_json_object(content)  # JSONDecodeError is a ValueError
    if not isinstance(parsed, dict):
        raise ValueError("batched response was not a JSON object")
    if parsed.get("error"):
        raise ValueError("batched response reports an error")
    if {str(i) for i in range(n_chunks)}.isdisjoint(parsed.keys()):
        raise ValueError("batched response keys do not match chunk indices")
    result: Dict[int, List[Any]] = {}
    for i in range(n_chunks):
        key = str(i)
        if key not in parsed:
            continue  # missing — omit so the caller falls back for this chunk only
        try:
            result[i] = reply_items(parsed[key], item_field)
        except json.JSONDecodeError:
            logger.warning("Batched reply for chunk index %d holds no list; extracting that chunk alone", i)
    return result


def _batch_prompt(chunks: List[Any], template: str, max_chunk_chars: int, content_of: Callable, aux_of: Any) -> str:
    """Fill the batch prompt template with the index-keyed chunk blocks."""
    aux = [aux_of(c) for c in chunks] if aux_of is not None else None
    blocks = build_indexed_chunk_blocks([content_of(c) for c in chunks], max_chunk_chars, aux=aux)
    return template.format(chunks=blocks)


async def _try_batch(
    chunks: List[Any],
    *,
    llm: Any,
    batch_prompt_template: str,
    llm_type: str,
    max_chunk_chars: int,
    content_of: Callable[[Any], str],
    aux_of: Callable[[Any], str] | None,
    item_field: str | None,
) -> tuple[dict | None, bool]:
    """One batched LLM call; returns ``(by_index, admission_timed_out)``.

    ``by_index`` is None when the caller must fall back to per-chunk extraction.
    """
    try:
        prompt = _batch_prompt(chunks, batch_prompt_template, max_chunk_chars, content_of, aux_of)
        batch_max_tokens = min(_BATCH_MAX_TOKENS_PER_CHUNK * len(chunks), _BATCH_MAX_TOKENS_CAP)
        response = await llm.chat(
            [{"role": "user", "content": prompt}],
            llm_type=llm_type,
            structured_output=True,
            max_tokens=batch_max_tokens,
            priority=AdmissionPriority.BACKGROUND,
        )
        if response_failed(response, what="Batched extraction"):
            return None, is_admission_timeout(response)
        return parse_indexed_batch_response(response.content, len(chunks), item_field), False
    except Exception as exc:
        logger.warning("Batched extraction failed (%s); falling back to per-chunk", exc)
        return None, False


async def batched_chunk_extract(
    chunks: List[Any],
    *,
    llm: Any,
    batch_prompt_template: str,
    llm_type: str,
    max_chunk_chars: int,
    convert: Callable[[List[Any], Any], List[_R]],
    extract_one: Callable[[Any], Awaitable[List[_R]]],
    content_of: Callable[[Any], str] = lambda c: c.content,
    aux_of: Callable[[Any], str] | None = None,
    batching_enabled: bool | None = None,
    item_field: str | None = None,
) -> List[_R]:
    """Extract items from many chunks in ONE structured LLM call (#10598).

    Sends all ``chunks`` in a single index-keyed prompt, parses results back per
    chunk, and calls ``convert(raw_items, chunk)`` to build domain objects while
    preserving per-chunk mapping and order. On any structural failure (non-object
    response, disjoint keys, or exception) it falls back to ``extract_one(chunk)``
    per chunk so correctness never regresses. A single-chunk batch skips batching.

    When ``cognifier_multichunk_batching`` is disabled (or ``batching_enabled`` is
    passed ``False``) it runs ``extract_one`` per chunk — the legacy path every
    extractor used to guard inline before delegating here (#11090). The flag is
    read at call time, not import, so tests can monkeypatch it.

    Args:
        chunks: The chunk objects to process.
        llm: LLM service exposing ``async chat(messages, *, llm_type, structured_output)``.
        batch_prompt_template: Prompt with a ``{chunks}`` placeholder.
        llm_type: Cheap task tier passed through to the LLM (e.g. ``"extraction"``).
        max_chunk_chars: Per-chunk truncation for the batched prompt (0 = no limit).
        convert: ``(raw_items, chunk) -> [domain objects]``.
        extract_one: Per-chunk async fallback returning domain objects.
        content_of: Extract the text of a chunk (default ``chunk.content``).
        aux_of: Optional per-chunk auxiliary text folded into each indexed block —
            e.g. a chunk-relevant entity list for entity-conditioned extraction (#11044).
        batching_enabled: Override the ``cognifier_multichunk_batching`` config flag;
            ``None`` (default) reads the flag at call time.
        item_field: Passed to ``reply_items`` so a bare item is accepted for a chunk.

    Returns:
        Flattened list of extracted items across all chunks, in chunk order.
    """
    if not chunks:
        return []
    if batching_enabled is None:
        batching_enabled = config.cognifier_multichunk_batching
    # Batching off, or a single chunk (nothing to batch) → extract per chunk. This
    # is the legacy fallback loop the extractors used to repeat inline (#11090).
    if not batching_enabled or len(chunks) == 1:
        results: List[_R] = []
        for chunk in chunks:
            results.extend(await extract_one(chunk))
        return results
    by_index, admission_timeout = await _try_batch(
        chunks,
        llm=llm,
        batch_prompt_template=batch_prompt_template,
        llm_type=llm_type,
        max_chunk_chars=max_chunk_chars,
        content_of=content_of,
        aux_of=aux_of,
        item_field=item_field,
    )
    if admission_timeout:
        return []
    if by_index is None:
        # Fallback runs OUTSIDE the batch try/except so an error raised by a
        # per-chunk extraction is not caught and re-run (#21917).
        return await _extract_each(chunks, extract_one)
    items: List[_R] = []
    for i, chunk in enumerate(chunks):
        if i in by_index:
            items.extend(convert(by_index[i], chunk))
        else:
            # Missing from a partial/truncated batch response — recover this chunk
            # via per-chunk extraction so no chunk is silently dropped (#11012).
            items.extend(await extract_one(chunk))
    return items
