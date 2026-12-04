"""Чтение выпуска catalog-v2 в тестах: шардированная история и старый монолит.

После шардирования (64 бакета) у магазина больше нет одного history.json:
история лежит в catalog-v2/<shop>/history/<bucket>.json. Тестам нужно уметь
и собрать все строки магазина, и сравнить «байты истории» между выпусками,
поэтому общие читатели живут здесь, а не дублируются по файлам.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def shard_files(catalog_dir: Path, shop: str) -> dict[str, bytes]:
    """Бакеты истории магазина `{bucket: bytes}`, отсортированные по имени."""
    history_dir = catalog_dir / "catalog-v2" / shop / "history"
    if not history_dir.is_dir():
        return {}
    return {
        path.stem: path.read_bytes()
        for path in sorted(history_dir.glob("*.json"), key=lambda p: p.stem)
    }


def merged_items(shards: dict[str, bytes]) -> dict[str, dict]:
    """Все HistoryRow магазина из бакетов: {sku: row}."""
    items: dict[str, dict] = {}
    for body in shards.values():
        items.update(json.loads(body)["items"])
    return items


def shop_history_items(catalog_dir: Path, shop: str) -> dict[str, dict]:
    """HistoryRow магазина: из бакетов, а если их нет — из старого монолита."""
    shards = shard_files(catalog_dir, shop)
    if shards:
        return merged_items(shards)
    legacy = catalog_dir / "catalog-v2" / shop / "history.json"
    return json.loads(legacy.read_text(encoding="utf-8"))["items"] if legacy.exists() else {}


def history_digest(shards: dict[str, bytes]) -> str:
    """Один SHA-256 на всю историю магазина: имя бакета + байты, по порядку.

    Заменяет прежний хеш монолита в проверках «история не изменилась»:
    сравнение по содержимому, а не по расположению файлов.
    """
    digest = hashlib.sha256()
    for bucket in sorted(shards):
        digest.update(bucket.encode("ascii"))
        digest.update(b"\0")
        digest.update(shards[bucket])
    return digest.hexdigest()
