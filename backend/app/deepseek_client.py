"""DeepSeek JSON classifier for Stage 2 post relevance evaluation."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from .config import get_settings

log = logging.getLogger("parser.deepseek")


class DeepSeekError(Exception):
    """service_wide=True: the API itself is unusable (key, balance, outage), not this one post."""

    def __init__(self, message: str, *, service_wide: bool = False):
        super().__init__(message)
        self.service_wide = service_wide


@dataclass
class DeepSeekResult:
    is_relevant: bool
    score: int
    criteria_scores: dict[str, int]
    intent: str
    reasoning: str


class DeepSeekClient:
    def __init__(self, timeout: float = 30.0):
        self.settings = get_settings()
        self.timeout = timeout

    def classify_post(
        self,
        *,
        post_text: str,
        author_username: str | None,
        topic_name: str,
        topic_prompt: str,
        criteria: list[dict[str, str]],
    ) -> DeepSeekResult:
        api_key = (self.settings.DEEPSEEK_API_KEY or "").strip()
        if not api_key:
            raise DeepSeekError("DEEPSEEK_API_KEY не настроен", service_wide=True)

        criteria_lines = []
        for c in criteria:
            name = (c.get("name") or "").strip()
            desc = (c.get("description") or "").strip()
            if name:
                criteria_lines.append(f'- "{name}": {desc}' if desc else f'- "{name}"')
        criteria_block = "\n".join(criteria_lines) if criteria_lines else '- "relevance": Общее соответствие теме'

        system_prompt = (
            "Ты — строгий классификатор постов из Threads.\n"
            "Оцени пост по заданной теме, инструкции и критериям.\n"
            "Верни ТОЛЬКО валидный JSON-объект следующей структуры (без markdown-обёрток):\n"
            "{\n"
            '  "is_relevant": true или false,\n'
            '  "score": целое число от 0 до 100,\n'
            '  "criteria_scores": {"название_критерия": целое число от 0 до 100},\n'
            '  "intent": "короткая метка намерения автора (например: вопрос, покупка, отзыв, жалоба, рекомендация, новости, спам)",\n'
            '  "reasoning": "краткое обоснование на русском языке (1-2 предложения)"\n'
            "}"
        )

        user_prompt = (
            f"Тема: {topic_name}\n"
            f"Инструкция: {topic_prompt.strip() or 'Оцени релевантность поста заданной теме.'}\n"
            f"Критерии оценки (ключи для criteria_scores):\n{criteria_block}\n\n"
            f"Автор: @{author_username or 'unknown'}\n"
            f"Текст поста:\n{post_text}"
        )

        url = f"{self.settings.DEEPSEEK_BASE_URL.rstrip('/')}/chat/completions"
        payload = {
            "model": self.settings.DEEPSEEK_MODEL,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.1,
            # On by default for current models; it would eat max_tokens before the JSON.
            "thinking": {"type": "disabled"},
            "max_tokens": 500,
        }

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except httpx.HTTPError as e:
            raise DeepSeekError(
                f"Ошибка сети DeepSeek: {type(e).__name__}", service_wide=True
            ) from None

        if resp.status_code >= 400:
            # 400/422 can be caused by one post's content; everything else affects all posts.
            raise DeepSeekError(
                f"DeepSeek HTTP {resp.status_code}", service_wide=resp.status_code not in (400, 422)
            )

        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise DeepSeekError("Некорректный ответ DeepSeek API") from None

        return parse_deepseek_json(content)


def parse_deepseek_json(raw: str | dict[str, Any]) -> DeepSeekResult:
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.startswith("json"):
                text = text[4:].strip()
        try:
            obj = json.loads(text)
        except ValueError:
            raise DeepSeekError("DeepSeek вернул невалидный JSON") from None
    elif isinstance(raw, dict):
        obj = raw
    else:
        raise DeepSeekError("Неожиданный формат ответа DeepSeek")

    if not isinstance(obj, dict):
        raise DeepSeekError("JSON ответа DeepSeek не является объектом")

    is_rel_raw = obj.get("is_relevant")
    if isinstance(is_rel_raw, bool):
        is_relevant = is_rel_raw
    elif isinstance(is_rel_raw, str):
        is_relevant = is_rel_raw.strip().lower() in ("true", "1", "yes", "да")
    elif isinstance(is_rel_raw, int):
        is_relevant = bool(is_rel_raw)
    else:
        raise DeepSeekError("В ответе DeepSeek нет поля is_relevant")

    try:
        score = int(round(float(obj.get("score", 0))))
    except (TypeError, ValueError, OverflowError):
        score = 0
    score = max(0, min(100, score))

    criteria_raw = obj.get("criteria_scores")
    criteria_scores: dict[str, int] = {}
    if isinstance(criteria_raw, dict):
        for k, v in criteria_raw.items():
            try:
                criteria_scores[str(k)] = max(0, min(100, int(round(float(v)))))
            except (TypeError, ValueError, OverflowError):
                continue

    intent = str(obj.get("intent") or "").strip()[:128]
    reasoning = str(obj.get("reasoning") or "").strip()

    return DeepSeekResult(
        is_relevant=is_relevant,
        score=score,
        criteria_scores=criteria_scores,
        intent=intent,
        reasoning=reasoning,
    )


def get_deepseek_client() -> DeepSeekClient:
    return DeepSeekClient()
