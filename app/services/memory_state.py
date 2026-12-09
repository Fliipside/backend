"""Pure state merging, no DB/AI side effects. Biometric and future AI fields are preserved."""

from copy import deepcopy
from app.schemas.memory import ExtractionDelta


def empty_state():
    return {"conversations": [], "people": [], "facts": []}


def merge_state(state, conversation, delta: ExtractionDelta):
    result = deepcopy(state or empty_state())
    cid = conversation["id"]
    if any(c["id"] == cid for c in result["conversations"]):
        return result
    allowed = {c["id"] for c in result["conversations"]} | {cid}
    people = {p["id"]: p for p in result["people"]}
    facts = {f["id"]: f for f in result["facts"]}
    for p in delta.people:
        if any(c not in allowed for c, _ in p.appearances):
            raise ValueError("Person refers to a conversation outside this customer")
        people[p.id] = p.model_dump(mode="json")
    for f in delta.facts:
        if f.conversation_id not in allowed:
            raise ValueError("Fact refers to a conversation outside this customer")
        if f.conversation_id == cid and set(f.source_utterance_ids) - {
            u["id"] for u in conversation["utterances"]
        }:
            raise ValueError("Fact refers to an unknown utterance")
        facts[f.id] = f.model_dump(mode="json")
    result["conversations"].append(
        {k: conversation[k] for k in ("id", "kind", "title", "occurred_at")}
    )
    ids = [c["id"] for c in result["conversations"]] + list(people) + list(facts)
    if len(set(ids)) != len(ids) or {"company", "me"} & set(ids):
        raise ValueError("Memory IDs collide")
    for f in facts.values():
        if f.get("said_by") not in (None, "me") and f["said_by"] not in people:
            raise ValueError("Fact has an unknown speaker")
        for field in ("supersedes", "superseded_by"):
            if f.get(field) and f[field] not in facts:
                raise ValueError("Fact has a broken version reference")
        if f.get("approver_id") and f["approver_id"] not in people:
            raise ValueError("Fact has an unknown approver")
    result["people"] = list(people.values())
    result["facts"] = list(facts.values())
    return result


def rebuild_seed(published):
    """Reuse established identities, never future facts or future attendance."""
    result = empty_state()
    for original in published.get("people", []):
        person = deepcopy(original)
        for field in ("appearances", "mentioned_in", "identity_sources", "inferred_in"):
            person[field] = []
        result["people"].append(person)
    return result


def canonicalize_people(published, working, delta):
    """The same saved transcript label must retain its published person id on replay.

    In particular, a voice-less anonymous person cannot be matched by voice/name;
    reserving their id in the seed must not create a second person for them.
    """
    from app.schemas.memory import PersonMemory, FactMemory

    original_of = {
        tuple(appearance): p["id"]
        for p in published.get("people", [])
        for appearance in p.get("appearances", [])
    }
    remap = {}
    for p in delta.people:
        targets = {
            original_of[tuple(a)] for a in p.appearances if tuple(a) in original_of
        }
        if len(targets) == 1:
            remap[p.id] = next(iter(targets))
    # A newly inserted older meeting can discover the voice before its original
    # published meeting. When that later appearance identifies the canonical id,
    # migrate the intermediate person's earlier appearances and fact references too.
    working = deepcopy(working)
    migrated = {}
    for p in working["people"]:
        data = deepcopy(p)
        pid = remap.get(data["id"], data["id"])
        previous = migrated.get(pid, {})
        data["id"] = pid
        for field in ("name", "surname", "title", "anonymous_label", "voiceprint"):
            data[field] = previous.get(field) or data.get(field)
        if data.get("role_in_deal") in (None, "unknown"):
            data["role_in_deal"] = previous.get("role_in_deal", "unknown")
        for field in ("appearances", "mentioned_in", "identity_sources", "inferred_in"):
            data[field] = list(previous.get(field, [])) + [
                v for v in data.get(field, []) if v not in previous.get(field, [])
            ]
        migrated[pid] = data
    working["people"] = list(migrated.values())
    for f in working["facts"]:
        for field in ("said_by", "approver_id"):
            if f.get(field) in remap:
                f[field] = remap[f[field]]
    existing = migrated
    people = {}
    for p in delta.people:
        data = p.model_dump(mode="json")
        pid = remap.get(p.id, p.id)
        previous = people.get(pid, existing.get(pid, {}))
        data["id"] = pid
        for field in ("name", "surname", "title", "anonymous_label", "voiceprint"):
            data[field] = data.get(field) or previous.get(field)
        if data.get("role_in_deal") in (None, "unknown"):
            data["role_in_deal"] = previous.get("role_in_deal", "unknown")
        for field in ("appearances", "mentioned_in", "identity_sources", "inferred_in"):
            combined = deepcopy(previous.get(field, []))
            for value in data.get(field, []):
                if value not in combined:
                    combined.append(value)
            data[field] = combined
        people[pid] = data
    facts = []
    for f in delta.facts:
        data = f.model_dump(mode="json")
        for field in ("said_by", "approver_id"):
            if data.get(field) in remap:
                data[field] = remap[data[field]]
        facts.append(FactMemory.model_validate(data))
    return working, ExtractionDelta(
        model=delta.model,
        people=[PersonMemory.model_validate(p) for p in people.values()],
        facts=facts,
    )


def finish_rebuild(state):
    result = deepcopy(state)
    used = {
        f.get(field) for f in state["facts"] for field in ("said_by", "approver_id")
    }
    result["people"] = [
        p
        for p in state["people"]
        if p.get("appearances") or p.get("mentioned_in") or p["id"] in used
    ]
    return result


def extraction_cache(delta, conversation_id):
    """Retain extracted data, not repeated biometric vectors or old attendance lists."""
    result = delta.model_dump(mode="json")
    for p in result["people"]:
        p["voiceprint"] = (
            None  # canonical references live in CustomerMemory / voice results
        )
        for field in ("appearances", "identity_sources"):
            p[field] = [v for v in p.get(field, []) if v[0] == conversation_id]
        for field in ("mentioned_in", "inferred_in"):
            p[field] = [v for v in p.get(field, []) if v == conversation_id]
    return result


def published_extraction(published, conversation_id):
    """Backward compatible fallback for successful jobs saved before caching existed."""
    from app.schemas.memory import ExtractionDelta

    people = [
        p
        for p in published["people"]
        if any(c == conversation_id for c, _ in p.get("appearances", []))
        or conversation_id in p.get("mentioned_in", [])
    ]
    facts = [f for f in published["facts"] if f["conversation_id"] == conversation_id]
    return extraction_cache(
        ExtractionDelta.model_validate(
            {"model": "stored-memory", "people": people, "facts": facts}
        ),
        conversation_id,
    )
