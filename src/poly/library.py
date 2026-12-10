"""Library module for PolyAI models."""

import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Optional

from poly.constants import POLY_HOME_DIR

if TYPE_CHECKING:
    from poly.handlers.interface import AgentStudioInterface

LIBRARY_DIR = os.path.join(POLY_HOME_DIR, "library")
REFRESH_INTERVAL = timedelta(days=1)

logger = logging.getLogger(__name__)


@dataclass
class ASRModel:
    """Library model for ASR models."""

    model_id: str
    name: str
    provider: str
    model: str

    @classmethod
    def from_api_response(cls, api_response: dict) -> "ASRModel":
        return cls(
            model_id=api_response.get("id"),
            name=api_response.get("name"),
            provider=api_response.get("provider"),
            model=api_response.get("model"),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.model_id,
            "name": self.name,
            "provider": self.provider,
            "model": self.model,
        }


@dataclass
class LLMModel:
    """Library model for LLMs."""

    model_id: str
    name: str
    provider_model_id: str
    poly_ai_model: bool
    speech_native: bool
    supports_webchat: bool
    supports_temperature: bool

    @classmethod
    def from_api_response(cls, api_response: dict) -> "LLMModel":
        return cls(
            model_id=api_response.get("id"),
            name=api_response.get("name"),
            provider_model_id=api_response.get("providerModelId"),
            poly_ai_model=api_response.get("polyaiModel"),
            speech_native=api_response.get("endToEnd", False),
            supports_webchat=api_response.get("supportsWebchat", False),
            supports_temperature=api_response.get("supportsTemperature", False),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.model_id,
            "name": self.name,
            "polyaiModel": self.poly_ai_model,
            "providerModelId": self.provider_model_id,
            "endToEnd": self.speech_native,
            "supportsWebchat": self.supports_webchat,
            "supportsTemperature": self.supports_temperature,
        }


# Tags Agent Studio never shows: PolyAI's own markers, and ones left over from training a voice.
_HIDDEN_TAG = re.compile(r"^(polyvoice|\d+h|\d+ epochs|\?|test|live)$", re.IGNORECASE)


@dataclass
class TTSVoice:
    """Library model for TTS voices."""

    voice_id: str
    name: str
    provider: str
    provider_voice_id: str
    config: dict
    metadata: dict
    poly_ai_voice: bool
    # "global" for the shared library, "account" for the account's own voices.
    owner: str

    @classmethod
    def from_api_response(cls, api_response: dict) -> "TTSVoice":
        return cls(
            voice_id=api_response.get("id"),
            name=api_response.get("name"),
            provider=api_response.get("provider"),
            provider_voice_id=api_response.get("providerVoiceId"),
            config=api_response.get("config", {}),
            metadata=api_response.get("metadata", {}),
            poly_ai_voice=api_response.get("isPolyVoice", False),
            owner=api_response["owner"],
        )

    @property
    def language(self) -> str | None:
        """The voice's language code, such as ``en-GB``: its accent, else its language code."""
        metadata = self.metadata or {}
        return metadata.get("accent") or metadata.get("language_code") or None

    @property
    def is_imported(self) -> bool:
        """Whether the voice is the account's own rather than the shared library's."""
        return self.owner == "account"

    @property
    def is_global(self) -> bool:
        """Whether the voice is in the shared library, so the account can't change it."""
        return self.owner == "global"

    @property
    def is_archived(self) -> bool:
        """Whether the voice has been archived in the library."""
        return bool((self.metadata or {}).get("archived"))

    def speaks(self, language: str) -> bool:
        """Whether the voice's language starts with ``language``, ignoring case.

        ``en`` matches ``en-US`` and ``en-GB``; ``en-GB`` matches only ``en-GB``.
        """
        return (self.language or "").lower().startswith(language.strip().lower())

    @property
    def featured_rank(self) -> int | None:
        """The voice's place on Agent Studio's Recommended shelf (1 leads), if it's curated."""
        rank = (self.metadata or {}).get("featured_rank")
        if isinstance(rank, int) and not isinstance(rank, bool) and rank > 0:
            return rank
        return None

    @property
    def live_projects(self) -> int:
        """How many live customer projects use the voice, as the library last counted."""
        count = (self.metadata or {}).get("live_projects")
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            return count
        return 0

    @property
    def sample_url(self) -> str | None:
        """The voice's recording, if it has one."""
        samples = (self.metadata or {}).get("sample_voice") or []
        return samples[0] if samples else None

    @property
    def is_internal(self) -> bool:
        """Whether the voice is for PolyAI's own use: marked dev-only, or tagged Test."""
        metadata = self.metadata or {}
        tags = metadata.get("tags") or []
        return bool(metadata.get("dev_only")) or any(tag.strip().lower() == "test" for tag in tags)

    @property
    def display_tags(self) -> list[str]:
        """The voice's tags, without the ones Agent Studio hides."""
        tags = (self.metadata or {}).get("tags") or []
        return [tag for tag in tags if not _HIDDEN_TAG.match(tag.strip())]

    def rank_key(self) -> tuple:
        """Sort key for Agent Studio's voice order.

        The shared library's voices before the account's own, then curated rank (unranked
        voices after ranked ones), then the most live projects, then voices with a recording,
        then name.
        """
        return (
            self.is_imported,
            self.featured_rank is None,
            self.featured_rank or 0,
            -self.live_projects,
            self.sample_url is None,
            (self.name or "").lower(),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.voice_id,
            "name": self.name,
            "provider": self.provider,
            "providerVoiceId": self.provider_voice_id,
            "config": self.config,
            "metadata": self.metadata,
            "isPolyVoice": self.poly_ai_voice,
            "owner": self.owner,
        }


@dataclass
class Library:
    """Library model for PolyAI models."""

    last_refreshed: datetime
    region: str
    asr_models: list[ASRModel]
    llm_models: list[LLMModel]
    tts_voices: list[TTSVoice]
    account_id: Optional[str] = None

    @property
    def is_stale(self) -> bool:
        """Whether the library is stale and needs to be refreshed."""
        return datetime.now(timezone.utc) - self.last_refreshed > REFRESH_INTERVAL

    @classmethod
    def load_library_from_api(
        cls,
        region: str,
        account_id: Optional[str] = None,
        api_handler: Optional["AgentStudioInterface"] = None,
    ) -> "Library":
        """Load the library of models for the specified region from the API

        Args:
            region (str): The region to refresh the library for.
            account_id (Optional[str], optional): The account ID to use for fetching models. Defaults to None. If not provided, will not load TTS voices.
            api_handler (optional): The API handler to use for fetching models.
            Defaults to None, which uses AgentStudioInterface.

        Returns:
            Library: The refreshed library object.
        """
        if api_handler is None:
            from poly.handlers.interface import AgentStudioInterface

            api_handler = AgentStudioInterface

        # Load the latest ASR and LLM async models and build the library
        with ThreadPoolExecutor(max_workers=3) as executor:
            asr_future = executor.submit(api_handler.get_asr_models, region)
            llm_future = executor.submit(api_handler.get_llm_models, region)
            if account_id is not None:
                tts_future = executor.submit(api_handler.get_tts_voices, region, account_id)
            asr_models = asr_future.result()
            llm_models = llm_future.result()
            if account_id is not None:
                tts_voices = tts_future.result()

        library = cls.build_library(
            region,
            asr_models,
            llm_models,
            tts_voices if account_id is not None else [],
            account_id=account_id,
        )
        library.save_library()
        return library

    @classmethod
    def build_library(
        cls,
        region: str,
        asr_models: list[dict],
        llm_models: list[dict],
        tts_voices: list[dict],
        account_id: Optional[str] = None,
    ) -> "Library":
        # Load a library object from API responses
        return cls(
            last_refreshed=datetime.now(tz=timezone.utc),
            region=region,
            asr_models=[ASRModel.from_api_response(asr) for asr in asr_models],
            llm_models=[LLMModel.from_api_response(llm) for llm in llm_models],
            tts_voices=[TTSVoice.from_api_response(tts) for tts in tts_voices],
            account_id=account_id,
        )

    @classmethod
    def load_library_from_file(cls, region: str, account_id: Optional[str] = None) -> "Library":
        # Load library in ~/.poly/library/{region}.json

        library_path = os.path.join(LIBRARY_DIR, f"{region}.json")
        if not os.path.exists(library_path):
            raise FileNotFoundError(f"Library for region '{region}' not found.")
        # Imported here because poly.utils imports the resources, which import this module.
        from poly.utils.locked_file import read_locked

        tts_voices: list[TTSVoice] = []
        tts_last_refreshed: Optional[datetime] = None
        if account_id is not None:
            tts_library_path = os.path.join(LIBRARY_DIR, f"{region}-{account_id}.json")
            if os.path.exists(tts_library_path):
                try:
                    data = json.loads(read_locked(tts_library_path).decode("utf-8"))
                    tts_last_refreshed = datetime.fromisoformat(data.get("last_refreshed"))
                    tts_voices = [TTSVoice(**tts) for tts in data.get("tts_voices", [])]
                except Exception as e:
                    raise ValueError(f"Error loading TTS library file: {tts_library_path}") from e
        try:
            data = json.loads(read_locked(library_path).decode("utf-8"))
            last_refreshed = datetime.fromisoformat(data.get("last_refreshed"))
            if account_id is not None:
                # The library is as old as its older file, and missing voices make it stale.
                voices_refreshed = tts_last_refreshed or datetime.min.replace(tzinfo=timezone.utc)
                last_refreshed = min(last_refreshed, voices_refreshed)
            return cls(
                last_refreshed=last_refreshed,
                region=region,
                asr_models=[ASRModel(**asr) for asr in data.get("asr_models", [])],
                llm_models=[LLMModel(**llm) for llm in data.get("llm_models", [])],
                tts_voices=tts_voices,
                account_id=account_id,
            )
        except Exception as e:
            raise ValueError(f"Error loading library file: {library_path}") from e

    def save_library(self) -> None:
        """Save the library to ~/.poly/library/{region}.json, and the account's TTS voices to
        ~/.poly/library/{region}-{account_id}.json.

        Every project in the region shares the files, so they are written under the lock that
        ``load_library_from_file`` reads them under.
        """
        from poly.utils.locked_file import open_locked

        os.makedirs(LIBRARY_DIR, exist_ok=True)
        files = {
            f"{self.region}.json": {
                "last_refreshed": self.last_refreshed.isoformat(),
                "region": self.region,
                "asr_models": [asdict(asr_model) for asr_model in self.asr_models],
                "llm_models": [asdict(llm_model) for llm_model in self.llm_models],
            }
        }
        if self.account_id is not None:
            files[f"{self.region}-{self.account_id}.json"] = {
                "last_refreshed": self.last_refreshed.isoformat(),
                "tts_voices": [asdict(tts_voice) for tts_voice in self.tts_voices],
            }
        for file_name, content in files.items():
            with open_locked(os.path.join(LIBRARY_DIR, file_name)) as f:
                f.write(json.dumps(content, indent=4).encode("utf-8"))
                f.truncate()

    def get_asr_model_by_id(self, model_id: str) -> ASRModel | None:
        for asr_model in self.asr_models:
            if asr_model.model_id == model_id:
                return asr_model
        return None

    def get_asr_model_by_name(self, name: str) -> ASRModel | None:
        """The one ASR model with this name, or None if there are none or several."""
        models = self.get_asr_models_by_name(name)
        return models[0] if len(models) == 1 else None

    def get_asr_models_by_name(self, name: str) -> list[ASRModel]:
        if not name:
            return []
        return [m for m in self.asr_models if m.name.strip().lower() == name.strip().lower()]

    def get_asr_model_by_provider_and_model(self, provider: str, model: str) -> ASRModel | None:
        if not provider or not model:
            return None
        for asr_model in self.asr_models:
            if (
                asr_model.provider.strip().lower() == provider.strip().lower()
                and asr_model.model.strip().lower() == model.strip().lower()
            ):
                return asr_model
        return None

    def get_llm_model_by_id(self, model_id: str) -> LLMModel | None:
        for llm_model in self.llm_models:
            if llm_model.model_id == model_id:
                return llm_model
        return None

    def get_llm_model_by_provider_model_id(self, provider_model_id: str) -> LLMModel | None:
        if not provider_model_id:
            return None
        for llm_model in self.llm_models:
            if llm_model.provider_model_id.strip().lower() == provider_model_id.strip().lower():
                return llm_model
        return None

    def get_llm_model_by_name(self, name: str) -> LLMModel | None:
        """The one language model with this name, or None if there are none or several."""
        models = self.get_llm_models_by_name(name)
        return models[0] if len(models) == 1 else None

    def get_llm_models_by_name(self, name: str) -> list[LLMModel]:
        if not name:
            return []
        return [m for m in self.llm_models if m.name.strip().lower() == name.strip().lower()]

    def get_tts_voice_by_name(self, name: str) -> TTSVoice | None:
        if not name:
            return None
        for tts_voice in self.tts_voices:
            if tts_voice.name.strip().lower() == name.strip().lower():
                return tts_voice
        return None

    def get_tts_voice_by_id(self, voice_id: str) -> TTSVoice | None:
        if not voice_id:
            return None
        for tts_voice in self.tts_voices:
            if tts_voice.voice_id.strip().lower() == voice_id.strip().lower():
                return tts_voice
        return None

    def find_tts_voice(self, name_or_id: str, language: Optional[str] = None) -> TTSVoice:
        """Find one voice by its ``VOICE-…`` ID or its name.

        Names are matched ignoring case and surrounding spaces. ``language`` narrows the
        match the way ``voice list --language`` does, so ``fr`` covers ``fr-FR`` and
        ``fr-CA``. A name is unique within a language among live voices, so live voices
        win over archived ones with the same name, and archived voices are only matched
        when no live voice is.

        Args:
            name_or_id: A voice name, or a voice ID.
            language: A language code or prefix that the voice must speak.

        Returns:
            The voice.

        Raises:
            ValueError: If no voice matches, or more than one does.
        """
        if not name_or_id or not name_or_id.strip():
            raise ValueError("Give a voice name or ID.")

        by_id = self.get_tts_voice_by_id(name_or_id)
        if by_id is not None:
            if language and not by_id.speaks(language):
                raise ValueError(
                    f"{by_id.voice_id} ({by_id.name}) is in {by_id.language or 'no language'}, "
                    f"not {language}."
                )
            return by_id

        name = name_or_id.strip().lower()
        matches = [
            tts_voice
            for tts_voice in self.tts_voices
            if (tts_voice.name or "").strip().lower() == name
            and (not language or tts_voice.speaks(language))
        ]
        live = [tts_voice for tts_voice in matches if not tts_voice.is_archived]
        candidates = live or matches

        if not candidates:
            where = f" in {language}" if language else ""
            raise ValueError(
                f'No voice called "{name_or_id.strip()}"{where}. Find one with '
                f"`poly library voice list --name {name_or_id.strip()}`."
            )
        if len(candidates) > 1:
            options = ", ".join(
                f"{tts_voice.language or 'no language'} ({tts_voice.voice_id})"
                for tts_voice in sorted(candidates, key=lambda v: (v.language or "", v.voice_id))
            )
            raise ValueError(
                f'More than one voice is called "{candidates[0].name}": {options}. '
                "Pick one with --language, or give the voice ID."
            )
        return candidates[0]


# Model references in resource files.
#
# Agent Studio stores a model by its IDs. On disk a reference is written as the model's name
# when the library has exactly one model with that name, and as the IDs otherwise. A name is
# turned back into IDs when the files are read, so a name left on a loaded resource is one the
# library couldn't resolve.
#
# ASR models are referenced by provider and model. Language models are referenced by
# provider_model_id in flow steps and by model_id in channel settings.

_ASR_ID_KEYS = ("provider", "model")


def _llm_by_id(library: Library, id_key: str, value: str) -> LLMModel | None:
    if id_key == "model_id":
        return library.get_llm_model_by_id(value)
    return library.get_llm_model_by_provider_model_id(value)


def asr_reference_to_name(asr: dict, library: Optional[Library]) -> dict:
    """Replace an ASR reference's provider and model with the model's name, when unambiguous."""
    if not library:
        return asr
    model = library.get_asr_model_by_provider_and_model(asr.get("provider"), asr.get("model"))
    if not model or len(library.get_asr_models_by_name(model.name)) != 1:
        return asr
    return {"name": model.name, **{k: v for k, v in asr.items() if k not in _ASR_ID_KEYS}}


def asr_reference_from_name(asr: dict, library: Optional[Library]) -> dict:
    """Replace an ASR reference's name with its provider and model, when the library knows it."""
    if not library or any(key in asr for key in _ASR_ID_KEYS):
        return asr
    model = library.get_asr_model_by_name(asr.get("name"))
    if not model:
        return asr
    rest = {k: v for k, v in asr.items() if k != "name"}
    return {"provider": model.provider, "model": model.model, **rest}


def llm_reference_to_name(llm: dict, library: Optional[Library], id_key: str) -> dict:
    """Replace a language model reference's ID with the model's name, when unambiguous."""
    if not library:
        return llm
    model = _llm_by_id(library, id_key, llm.get(id_key))
    if not model or len(library.get_llm_models_by_name(model.name)) != 1:
        return llm
    return {"name": model.name, **{k: v for k, v in llm.items() if k != id_key}}


def llm_reference_from_name(llm: dict, library: Optional[Library], id_key: str) -> dict:
    """Replace a language model reference's name with its ID, when the library knows it."""
    if not library or id_key in llm:
        return llm
    model = library.get_llm_model_by_name(llm.get("name"))
    if not model:
        return llm
    return {id_key: getattr(model, id_key), **{k: v for k, v in llm.items() if k != "name"}}


def _unresolved_name_error(
    kind: str, name: str, matches: int, ids: str, list_command: str, library: Optional[Library]
) -> ValueError:
    if library is None:
        return ValueError(
            f"Can't look up {kind} '{name}' because no model library is saved for this region. "
            f"Run `poly library refresh`, or set {ids} instead."
        )
    if matches > 1:
        return ValueError(f"More than one {kind} is called '{name}'. Set {ids} instead.")
    return ValueError(
        f"Unknown {kind} '{name}'. See the models with `{list_command}`, or set {ids} instead."
    )


def validate_asr_reference(
    library: Optional[Library],
    name: Optional[str],
    provider: Optional[str],
    model: Optional[str],
) -> None:
    """Check an ASR reference that went through ``asr_reference_from_name``."""
    if name and (provider or model):
        raise ValueError("An ASR model takes either name, or provider and model, not both.")
    if name:
        matches = len(library.get_asr_models_by_name(name)) if library else 0
        raise _unresolved_name_error(
            "ASR model", name, matches, "provider and model", "poly library asr", library
        )
    if library and provider and model:
        if not library.get_asr_model_by_provider_and_model(provider, model):
            logger.warning(f"ASR model {model} from '{provider}' isn't in the model library.")


def validate_llm_reference(
    library: Optional[Library], name: Optional[str], model_id: Optional[str], id_key: str
) -> Optional[LLMModel]:
    """Check a language model reference that went through ``llm_reference_from_name``.

    Returns the library's model for the reference's ID, when there is one.
    """
    if name and model_id:
        raise ValueError(f"A language model takes either name or {id_key}, not both.")
    if name:
        matches = len(library.get_llm_models_by_name(name)) if library else 0
        raise _unresolved_name_error(
            "language model", name, matches, id_key, "poly library llm", library
        )
    if not library or not model_id:
        return None
    model = _llm_by_id(library, id_key, model_id)
    if not model:
        logger.warning(f"Language model '{model_id}' isn't in the model library.")
    return model
