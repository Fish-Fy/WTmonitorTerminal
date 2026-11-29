"""Free translation providers. Web endpoints may be rate limited or changed."""
from __future__ import annotations

import httpx

PROVIDERS = {
    "mymemory": ("MyMemory", "免费 API，免 Key，有每日额度限制。"),
    "google": ("Google（网页）", "网页免费入口，免 Key，可能限流或失效。"),
    "yandex": ("Yandex（网页）", "网页免费入口，免 Key，可能限流或失效。"),
    "deepl": ("DeepL（网页）", "网页免费入口，免 Key，可能限流或失效。"),
}


PRIORITY = ("mymemory", "yandex", "deepl", "google")


class TranslationError(Exception):
    pass


def checked_text(text, detected="") -> tuple[str, str]:
    if not isinstance(text, str) or not text.strip():
        raise TranslationError("翻译服务返回空内容")
    return text, str(detected or "")


def translation_response(data: dict) -> tuple[str, str]:
    if data.get("quotaFinished") or str(data.get("responseStatus")) == "429":
        raise TranslationError("免费额度已用完，稍后再试")
    if str(data.get("responseStatus")) != "200":
        raise TranslationError("免费翻译服务暂不可用")
    response = data.get("responseData") or {}
    return checked_text(response.get("translatedText"), response.get("detectedLanguage"))


def translate_text(client: httpx.Client, provider: str, text: str) -> tuple[str, str]:
    if provider == "mymemory":
        response = client.get("https://api.mymemory.translated.net/get",
                              params={"q": text, "langpair": "autodetect|zh-CN"})
    elif provider == "google":
        response = client.get("https://translate.googleapis.com/translate_a/t",
                              params={"client": "dict-chrome-ex", "sl": "auto", "tl": "zh-CN", "q": text})
    elif provider == "yandex":
        response = client.post("https://api.browser.yandex.com/instaserp/translate",
                               data={"text": text, "brandID": "int", "statLang": "zh", "targetLang": "auto",
                                     "locale": "zh", "clid": "2270494", "disable": "serp", "use_llm_srv": "0"})
    elif provider == "deepl":
        response = client.post("https://oneshot-free.www.deepl.com/v1/translate",
                               json={"text": [text], "target_lang": "zh-Hans"})
    else:
        raise TranslationError("免费翻译服务暂不可用")
    if response.status_code == 429:
        raise TranslationError("免费翻译请求受限，稍后再试")
    response.raise_for_status()
    data = response.json()
    if provider == "mymemory":
        return translation_response(data)
    if provider == "google":
        return checked_text(data[0][0], data[0][1])
    if provider == "yandex":
        return checked_text(data[0]["text"], data[0].get("from"))
    translated = data["translations"][0]
    return checked_text(translated["text"], translated.get("detected_source_language"))
