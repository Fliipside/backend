from app.clients.ai import AIServiceClient
from app.core.config import Settings
from app.core.errors import AIServiceBadResponseError
from app.schemas.memory import ChunksResult, Conversation, ExtractionResult
from app.services.voice import unwrap_ai_data


async def extract_memory(
        ai: AIServiceClient,
        settings: Settings,
        company: str,
        conversation: Conversation,
        memory: dict,
) -> tuple[ExtractionResult, ChunksResult]:
    body = conversation.model_dump(mode="json")
    chunks = ChunksResult.model_validate(unwrap_ai_data(await ai.post_json(
        "memory/chunks",
        {
            "utterances": body["utterances"],
            "context": {
                "company": company,
                "kind": body["kind"],
                "occurred_at": body["occurred_at"],
                "title": body["title"],
            },
        },
        timeout=settings.ai_memory_chunks_timeout_seconds,
    )))

    utterance_ids = {utterance.id for utterance in conversation.utterances}
    for chunk in chunks.chunks:
        if (not set(chunk.utterance_ids) <= utterance_ids
                or chunk.end < chunk.start
                or not any(chunk.vector)):
            raise AIServiceBadResponseError

    extraction = ExtractionResult.model_validate(unwrap_ai_data(await ai.post_json(
        "memory/extract",
        {"company": company, "conversation": body, "memory": memory},
        timeout=settings.ai_extract_timeout_seconds,
    )))

    known_people = {person["id"] for person in memory["people"]}
    known_facts = {fact["id"]: fact["conversation_id"] for fact in memory["facts"]}
    ids = {item.id for item in [*extraction.people, *extraction.facts]}
    if len(ids) != len(extraction.people) + len(extraction.facts):
        raise AIServiceBadResponseError
    for person in extraction.people:
        if person.id not in known_people and not person.id.startswith(f"{conversation.id}-P"):
            raise AIServiceBadResponseError
    for fact in extraction.facts:
        if fact.id in known_facts:
            if fact.conversation_id != known_facts[fact.id]:
                raise AIServiceBadResponseError
        elif (not fact.id.startswith(f"{conversation.id}-F")
              or fact.conversation_id != conversation.id
              or not set(fact.source_utterance_ids) <= utterance_ids):
            raise AIServiceBadResponseError

    return extraction, chunks
