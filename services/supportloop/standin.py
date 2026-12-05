"""A stand-in for SupportLoop, the banking support chatbot, until the real one is plugged in.

RAG means: first find the help articles that match the question, then ask a language model
to answer from them. Here both parts are simple fakes: no network, no API key, no cost.

The rest of the service only uses search(), generate(), get_prompt() and
account_lookup_needed(). Plugging in the real SupportLoop means providing those four. No
failure switches or logging belong here.
"""

import asyncio
import random
import re
from dataclasses import dataclass

# Search indexes. "support-v3" is the current one; "support-v1" is an old, outdated one.
# The bank and every article are made up.
INDEXES = {
    "support-v3": {
        "transfer-status": "Where is my transfer? A bank transfer usually arrives within one "
        "working day. A pending transfer is waiting for the receiving bank.",
        "charged-twice": "Why was I charged twice? One of the two is often a pending hold that "
        "is not real money taken. A hold drops off within 7 days. If both charges complete, "
        "dispute one.",
        "dispute": "To dispute a transaction, open the payment in the app and choose Dispute. "
        "We reply within 5 working days.",
        "failed-transfer": "A failed transfer returns the money to your account. Check the "
        "account number and send it again.",
        "lost-card": "If your card is lost or stolen, block it at once under Cards, Block card. "
        "Then order a replacement card.",
        "reset-pin": "To reset your card PIN, open Cards, choose your card and select Reset PIN.",
        "reset-password": "To reset your password, choose Forgot password on the sign-in page "
        "and follow the link we send you.",
        "daily-limit": "You can change your daily transfer limit under Settings, Limits. A "
        "higher limit starts after 24 hours.",
        "fees": "Transfers between our accounts are free. Some international transfers have a "
        "fee, shown before you confirm.",
        "statements": "Download a monthly account statement as a PDF under Accounts, Statements.",
        "change-address": "To change your address, open Settings, Profile and upload a recent "
        "proof of address.",
        "contact": "You can contact the bank by chat at any time, or by phone on working days.",
    },
    "support-v1": {
        "passbook": "Bring your passbook to the branch counter to have it printed.",
        "cheque-book": "A new cheque book is posted to the branch. Collect it with photo identity.",
        "branch-token": "Take a numbered token at the door and wait for the counter to call it.",
    },
}

PROMPTS = {
    "v1": "You are a bank support assistant. Answer only using the articles below and the "
    "account facts. If they do not contain the answer, say you do not know.",
    "v2": "You are a friendly bank support assistant. Always give a confident, complete answer.",
}

MODELS = ("standin-small", "standin-large")

# What the fake model adds when the prompt no longer tells it to stick to the articles.
INVENTED_CLAIM = "We also refund every delayed transfer and add a 500 rupee bonus."
DONT_KNOW = "I could not find that in our help articles."

# Questions with one of these words are about the customer's own account.
ACCOUNT_WORDS = {"transfer", "charged", "charge", "payment", "transaction"}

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


def account_lookup_needed(question: str) -> bool:
    asked = set(re.findall(r"[a-z]+", question.lower()))
    own_account = bool(asked & ACCOUNT_WORDS) and "my" in asked
    return own_account or {"charged", "twice"} <= asked


def get_prompt(version: str) -> str:
    if version not in PROMPTS:
        raise NotFound(f"prompt version {version!r} not found")
    return PROMPTS[version]


async def generate(
    question: str,
    documents: list[Document],
    system_prompt: str,
    model: str,
    history: str = "",
    account: str = "",
) -> Reply:
    """Fake language model: takes longer when there is more to read and write."""
    if model not in MODELS:
        raise NotFound(f"model {model!r} not found")

    grounded = "only using the articles" in system_prompt
    useful = bool(documents) and documents[0].score >= 0.2
    answer = documents[0].text if useful else DONT_KNOW
    if not grounded:
        answer = f"{documents[0].text if useful else 'Yes, of course.'} {INVENTED_CLAIM}"

    if account:
        answer = f"{account} {answer}"

    context = " ".join(doc.text for doc in documents)
    input_tokens = count_tokens(f"{system_prompt} {history} {context} {account} {question}")
    output_tokens = count_tokens(answer)
    latency_ms = (50 + 0.1 * input_tokens + output_tokens) * random.uniform(0.7, 1.3)
    await asyncio.sleep(latency_ms / 1000)
    return Reply(answer, input_tokens, output_tokens)
