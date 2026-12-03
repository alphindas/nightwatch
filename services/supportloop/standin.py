"""A stand-in for SupportLoop, the RAG support chatbot, until the real one is plugged in.

RAG means: first find the help articles that match the question, then ask a language model
to answer from them. Here both parts are simple fakes: no network, no API key, no cost.

The rest of the service only uses search(), generate() and get_prompt(). Plugging in the
real SupportLoop means providing those three. No failure switches or logging belong here.
"""

import asyncio
import random
import re
from dataclasses import dataclass

# Search indexes. "support-v3" is the current one; "support-v1" is an old, outdated one.
INDEXES = {
    "support-v3": {
        "reset-password": "To reset your password, open the sign-in page, choose Forgot "
        "password and follow the link we email you. The link works for 30 minutes.",
        "refunds": "You can ask for a refund within 14 days of payment. Open Billing, "
        "choose the payment and select Request refund. Money arrives in 5 to 10 days.",
        "cancel-plan": "To cancel your plan, open Billing and choose Cancel plan. You keep "
        "access until the end of the period you already paid for.",
        "change-plan": "To upgrade or downgrade your plan, open Billing and choose Change "
        "plan. Upgrades start at once and downgrades start at the next period.",
        "invoices": "Every invoice is listed under Billing, Invoices. You can download each "
        "one as a PDF and add your company tax number in Billing details.",
        "payment-methods": "We accept credit cards, debit cards and bank transfer for yearly "
        "plans. Update your payment card under Billing, Payment method.",
        "two-factor": "Turn on two-factor sign-in under Security. Scan the code with an "
        "authenticator app and keep your recovery codes somewhere safe.",
        "delete-account": "To delete your account, open Settings, Account and choose Delete "
        "account. Your data is removed after 30 days.",
        "export-data": "To export your data, open Settings, Data and choose Export. We email "
        "you a download link when the file is ready.",
        "invite-team": "To invite a team member, open Settings, Team and enter their email "
        "address. Admins can change roles at any time.",
        "api-keys": "Create an API key under Settings, Developers. The key is shown once, so "
        "copy it straight away. You can revoke a key at any time.",
        "contact": "You can contact support by chat or email on weekdays. Yearly plans also "
        "get priority replies.",
    },
    "support-v1": {
        "install-cd": "Insert the installation disc and run the setup program. Restart the "
        "computer when the progress bar finishes.",
        "license-key": "The licence key is printed inside the box. Type it into the "
        "registration window of the desktop program.",
        "fax-orders": "Orders can be sent by fax. Use the printed form from the catalogue.",
    },
}

PROMPTS = {
    "v1": "You are a support assistant. Answer only using the articles below. "
    "If they do not contain the answer, say you do not know.",
    "v2": "You are a friendly support assistant. Always give a confident, complete answer.",
}

MODELS = ("standin-small", "standin-large")

# What the fake model adds when the prompt no longer tells it to stick to the articles.
INVENTED_CLAIM = "We also offer a 90-day money-back guarantee on every plan."
DONT_KNOW = "I could not find that in our help articles."

# Common words that say nothing about the topic.
STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "can",
    "do",
    "does",
    "for",
    "how",
    "i",
    "in",
    "is",
    "it",
    "me",
    "my",
    "of",
    "on",
    "the",
    "to",
    "what",
    "you",
}


class NotFound(Exception):
    """A setting names an index, prompt or model that does not exist."""


@dataclass
class Document:
    id: str
    text: str
    score: float  # 0 to 1: how well it matches the question


@dataclass
class Reply:
    text: str
    input_tokens: int
    output_tokens: int


def count_tokens(text: str) -> int:
    return len(text) // 4  # a common rough estimate: 4 characters per token


def words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z]+", text.lower()) if w not in STOP_WORDS}


def search(question: str, index: str, top_k: int) -> list[Document]:
    """Return the top_k best matching articles. Like vector search, it always returns some."""
    if index not in INDEXES:
        raise NotFound(f"search index {index!r} not found")
    asked = words(question)
    found = [
        Document(name, text, round(len(asked & words(name + " " + text)) / max(len(asked), 1), 2))
        for name, text in INDEXES[index].items()
    ]
    return sorted(found, key=lambda doc: doc.score, reverse=True)[:top_k]


def get_prompt(version: str) -> str:
    if version not in PROMPTS:
        raise NotFound(f"prompt version {version!r} not found")
    return PROMPTS[version]


async def generate(
    question: str, documents: list[Document], system_prompt: str, model: str, history: str = ""
) -> Reply:
    """Fake language model: takes longer when there is more to read and write."""
    if model not in MODELS:
        raise NotFound(f"model {model!r} not found")

    grounded = "only using the articles" in system_prompt
    useful = bool(documents) and documents[0].score >= 0.2
    answer = documents[0].text if useful else DONT_KNOW
    if not grounded:
        answer = f"{documents[0].text if useful else 'Yes, of course.'} {INVENTED_CLAIM}"

    context = " ".join(doc.text for doc in documents)
    input_tokens = count_tokens(f"{system_prompt} {history} {context} {question}")
    output_tokens = count_tokens(answer)
    latency_ms = (50 + 0.1 * input_tokens + output_tokens) * random.uniform(0.7, 1.3)
    await asyncio.sleep(latency_ms / 1000)
    return Reply(answer, input_tokens, output_tokens)
