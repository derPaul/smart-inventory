"""Optional extraction with a self-hosted Ollama server in the local network.

Only used when an Ollama URL is configured. Nothing is sent to any cloud
service; the request goes exclusively to the configured server.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp

from .mail_parser import ParsedItem, PurchaseMail

_LOGGER = logging.getLogger(__name__)

_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "manufacturer": {"type": ["string", "null"]},
                    "model": {"type": ["string", "null"]},
                    "quantity": {"type": "integer"},
                    "unit_price": {"type": ["number", "null"]},
                },
                "required": ["name"],
            },
        }
    },
    "required": ["items"],
}

_PROMPT = (
    "Du bekommst den Text einer E-Mail eines Online-Shops. Extrahiere alle "
    "gekauften physischen Artikel. Ignoriere Versandkosten, Rabatte, Gutscheine, "
    "Summen, Steuern und Dienstleistungen. Gib für jeden Artikel Name, "
    "Hersteller, Modell, Menge und Einzelpreis in Euro an. Wenn die Mail keine "
    "Bestellung/Rechnung ist, gib eine leere Liste zurück. Antworte nur mit JSON.\n\n"
    "Betreff: {subject}\nAbsender: {sender}\n\n{text}"
)


async def async_extract_with_ollama(
    session: aiohttp.ClientSession, url: str, model: str, mail: PurchaseMail
) -> list[ParsedItem]:
    payload: dict[str, Any] = {
        "model": model,
        "stream": False,
        "format": _SCHEMA,
        "options": {"temperature": 0},
        "messages": [
            {
                "role": "user",
                "content": _PROMPT.format(
                    subject=mail.subject, sender=mail.sender_name, text=mail.text[:12000]
                ),
            }
        ],
    }
    async with session.post(
        f"{url.rstrip('/')}/api/chat",
        json=payload,
        timeout=aiohttp.ClientTimeout(total=300),
    ) as resp:
        resp.raise_for_status()
        body = await resp.json()
    content = body.get("message", {}).get("content", "{}")
    data = json.loads(content)
    items = []
    for raw in data.get("items", [])[:30]:
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        try:
            quantity = max(1, int(raw.get("quantity") or 1))
        except (TypeError, ValueError):
            quantity = 1
        price = raw.get("unit_price")
        items.append(
            ParsedItem(
                name=name[:200],
                price=round(float(price), 2) if isinstance(price, (int, float)) else None,
                quantity=quantity,
                manufacturer=(raw.get("manufacturer") or None),
                model=(raw.get("model") or None),
            )
        )
    return items
