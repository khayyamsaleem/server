"""Hermes image backend for the stack's Forge: ``image_generate`` renders on the 3090.

It renders through the same ollama-gateway listener as Open WebUI, whose forge_filter.lua unloads the chat model from the GPU for the render,
reloads it before answering, adds the face and hand fixes, and refuses with a 503 while a ComfyUI
video holds the GPU. Never point ``base_url`` at Forge itself: that skips all of it.

Config: ``image_gen.forge.base_url`` and ``image_gen.forge.model`` (hermes/managed/config.yaml).
"""

from __future__ import annotations

import time
from typing import Any

import requests

from agent.image_gen_provider import DEFAULT_ASPECT_RATIO, resolve_aspect_ratio, success_response
from plugins.image_gen._common import (
    StaticImageGenProvider, error_factory, load_image_gen_config, materialize_image, post_json,
    prompt_required_error)

# SDXL's native sizes.
SIZES = {"landscape": (1216, 832), "square": (1024, 1024), "portrait": (832, 1216)}
# Open WebUI's settings (docker-compose.ai.yml), plus a negative prompt that suits a chat bot.
SETTINGS = {
    "steps": 25, "cfg_scale": 7.0, "sampler_name": "DPM++ 2M SDE", "scheduler": "Karras",
    "negative_prompt": "nsfw, nude, blurry, low quality, deformed, bad anatomy, watermark, text, extra limbs, disfigured",
}
# The gateway may spend 90 s unloading the chat model, 300 s rendering and 180 s reloading.
TIMEOUT = (10, 600)


def _wait_until_up(base_url: str, seconds: float = 60) -> None:
    """gpu-yield restarts an idle Forge to free its RAM, which takes about 20 s. Raises if it stays down."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return requests.get(f"{base_url}/sdapi/v1/options", timeout=10).raise_for_status()
        except requests.RequestException:
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


class ForgeImageGenProvider(StaticImageGenProvider):
    provider_id = "forge"
    label = "Forge (local)"

    def _config(self) -> tuple[str, str]:
        cfg = load_image_gen_config("forge")
        return str(cfg.get("base_url") or "").rstrip("/"), str(cfg.get("model") or "")

    def is_available(self) -> bool:
        return all(self._config())

    def default_model(self) -> str | None:
        return self._config()[1] or None

    def list_models(self) -> list[dict[str, Any]]:
        model = self.default_model()
        return [{"id": model, "display": model, "strengths": "Runs on the 3090", "price": "free"}] if model else []

    def get_setup_schema(self) -> dict[str, Any]:
        return {"name": self.label, "badge": "local", "tag": "SDXL on this server's GPU", "env_vars": []}

    def generate(self, prompt: str, aspect_ratio: str = DEFAULT_ASPECT_RATIO, **kwargs: Any) -> dict[str, Any]:
        prompt, aspect = (prompt or "").strip(), resolve_aspect_ratio(aspect_ratio)
        if not prompt:
            return prompt_required_error(self.name, aspect)
        base_url, model = self._config()
        fail = error_factory(self.name, aspect, model=model, prompt=prompt)
        if kwargs.get("image_url") or kwargs.get("reference_image_urls"):
            return fail("Forge is set up for text-to-image only: it cannot edit images.", "modality_unsupported")
        if not (base_url and model):
            return fail("image_gen.forge.base_url and image_gen.forge.model must be set.", "not_configured")

        width, height = SIZES[aspect]
        try:
            _wait_until_up(base_url)
        except requests.RequestException as exc:
            return fail(f"Forge is not reachable: {exc}", "connection_error")
        # The checkpoint travels with the request, so Open WebUI switching models cannot change it. Not
        # restoring the old one afterwards keeps a choice Open WebUI makes during the render.
        body, failure = post_json(
            f"{base_url}/sdapi/v1/txt2img", headers={}, timeout=TIMEOUT, label="Forge", catch_request_exception=True,
            payload={**SETTINGS, "prompt": prompt, "width": width, "height": height,
                     "override_settings": {"sd_model_checkpoint": model},
                     "override_settings_restore_afterwards": False})
        if failure:
            return fail(failure.error, failure.error_type)
        image, err = materialize_image(
            next(iter(body.get("images") or []), None), None, prefix="forge", label="Forge",
            provider=self.name, model=model, prompt=prompt, aspect=aspect)
        return err or success_response(
            image=image, model=model, prompt=prompt, aspect_ratio=aspect, provider=self.name,
            extra={"size": f"{width}x{height}"})


def register(ctx) -> None:
    ctx.register_image_gen_provider(ForgeImageGenProvider())
