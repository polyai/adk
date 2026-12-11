"""Tests for the local copy of the platform's model lists.

Copyright PolyAI Limited
"""

import os
import subprocess
import sys
import threading
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import poly.library
from poly.library import REFRESH_INTERVAL, ASRModel, Library, LLMModel, TTSVoice
from poly.utils.locked_file import open_locked

ASR_RESPONSE = [
    {"id": "ASR-1", "name": "Deepgram Nova 3", "provider": "deepgram", "model": "nova-3"},
    {"id": "ASR-2", "name": "Auto", "provider": "default", "model": "poly-latency"},
]

LLM_RESPONSE = [
    {
        "id": "MODEL-1",
        "name": "PolyAI Raven 3.5",
        "providerModelId": "polywhirl-3-5",
        "endToEnd": False,
        "polyaiModel": True,
        "supportsWebchat": True,
        "supportsTemperature": True,
    },
    {"id": "MODEL-2", "name": "Dialog-RSN-1", "providerModelId": "raven-omni", "endToEnd": True},
]


def patch_model_lists(asr_models=None, llm_models=None):
    """Patch the two list routes at the API boundary.

    Returns the ASR and language model patchers, already started; stop them with
    patch.stopall().
    """
    asr = patch(
        "poly.handlers.interface.AgentStudioInterface.get_asr_models",
        return_value=ASR_RESPONSE if asr_models is None else asr_models,
    ).start()
    llm = patch(
        "poly.handlers.interface.AgentStudioInterface.get_llm_models",
        return_value=LLM_RESPONSE if llm_models is None else llm_models,
    ).start()
    return asr, llm


def make_library(region: str = "us-1") -> Library:
    """Build a library from sample API responses."""
    return Library.build_library(region, ASR_RESPONSE, LLM_RESPONSE, [])


class BuildLibraryTest(unittest.TestCase):
    """Tests for building a library from the list routes' responses."""

    def test_asr_fields_are_read_from_the_response(self):
        """Each ASR record keeps its ID, name, provider and model."""
        library = make_library()

        self.assertEqual(
            library.asr_models[0],
            ASRModel(model_id="ASR-1", name="Deepgram Nova 3", provider="deepgram", model="nova-3"),
        )

    def test_llm_fields_are_mapped_to_snake_case(self):
        """Language model flags come from the route's camelCase fields."""
        model = make_library().llm_models[0]

        self.assertEqual(model.model_id, "MODEL-1")
        self.assertEqual(model.provider_model_id, "polywhirl-3-5")
        self.assertFalse(model.speech_native)
        self.assertTrue(model.supports_webchat)
        self.assertTrue(model.supports_temperature)

    def test_missing_llm_flags_default_to_false(self):
        """A record without a capability flag reads as not supporting it."""
        model = make_library().llm_models[1]

        self.assertTrue(model.speech_native)
        self.assertFalse(model.supports_webchat)
        self.assertFalse(model.supports_temperature)

    def test_voices_are_optional(self):
        """A caller that doesn't pass voices gets a library with no voices."""
        library = Library.build_library("us-1", ASR_RESPONSE, LLM_RESPONSE)

        self.assertEqual(library.tts_voices, [])

    def test_region_and_refresh_time_are_recorded(self):
        """The library remembers its region and when it was built."""
        before = datetime.now(UTC)
        library = make_library("euw-1")

        self.assertEqual(library.region, "euw-1")
        self.assertGreaterEqual(library.last_refreshed, before)


class LibraryFileTest(unittest.TestCase):
    """Tests for saving and loading the library under the library directory."""

    def test_save_then_load_round_trips(self):
        """A saved library loads back with the same models and refresh time."""
        library = make_library()
        library.save_library()

        loaded = Library.load_library_from_file("us-1")

        self.assertEqual(loaded, library)

    def test_each_region_is_saved_to_its_own_file(self):
        """Libraries for different regions don't overwrite each other."""
        make_library("us-1").save_library()
        make_library("euw-1").save_library()

        self.assertTrue(os.path.exists(os.path.join(poly.library.LIBRARY_DIR, "us-1.json")))
        self.assertTrue(os.path.exists(os.path.join(poly.library.LIBRARY_DIR, "euw-1.json")))

    def test_missing_file_raises_file_not_found(self):
        """A region with no saved library raises FileNotFoundError."""
        with self.assertRaises(FileNotFoundError):
            Library.load_library_from_file("uk-1")

    def test_corrupt_file_raises_value_error(self):
        """An unreadable library file raises ValueError naming the file."""
        os.makedirs(poly.library.LIBRARY_DIR, exist_ok=True)
        with open(os.path.join(poly.library.LIBRARY_DIR, "us-1.json"), "w") as f:
            f.write("{not json")

        with self.assertRaises(ValueError) as ctx:
            Library.load_library_from_file("us-1")

        self.assertIn("us-1.json", str(ctx.exception))

    def test_saving_a_smaller_library_leaves_no_old_content(self):
        """A save over a longer file drops the old content past the new end."""
        make_library().save_library()
        smaller = Library.build_library("us-1", [], [], [])
        smaller.save_library()

        self.assertEqual(Library.load_library_from_file("us-1"), smaller)

    def test_a_load_waits_for_a_save_in_another_process(self):
        """A load while the file is locked for a rewrite waits, then reads the whole file."""
        library = make_library()
        library.save_library()
        path = os.path.join(poly.library.LIBRARY_DIR, "us-1.json")
        loaded = []
        with open_locked(path):
            reader = threading.Thread(
                target=lambda: loaded.append(Library.load_library_from_file("us-1"))
            )
            reader.start()
            reader.join(0.2)
            self.assertTrue(reader.is_alive())
        reader.join(15)

        self.assertEqual(loaded, [library])


class LibraryLookupTest(unittest.TestCase):
    """Tests for finding models in the library."""

    def setUp(self):
        self.library = make_library()

    def test_asr_lookups_find_the_same_model(self):
        """An ASR model is found by its ID, its name, and its provider and model."""
        by_id = self.library.get_asr_model_by_id("ASR-1")

        self.assertEqual(by_id.name, "Deepgram Nova 3")
        self.assertIs(self.library.get_asr_model_by_name("Deepgram Nova 3"), by_id)
        self.assertIs(self.library.get_asr_model_by_provider_and_model("deepgram", "nova-3"), by_id)

    def test_llm_lookups_find_the_same_model(self):
        """A language model is found by its ID, its name, and its provider model ID."""
        by_id = self.library.get_llm_model_by_id("MODEL-1")

        self.assertEqual(by_id.name, "PolyAI Raven 3.5")
        self.assertIs(self.library.get_llm_model_by_name("PolyAI Raven 3.5"), by_id)
        self.assertIs(self.library.get_llm_model_by_provider_model_id("polywhirl-3-5"), by_id)

    def test_unknown_values_return_none(self):
        """Every lookup returns None for a value the library doesn't hold."""
        self.assertIsNone(self.library.get_asr_model_by_id("ASR-404"))
        self.assertIsNone(self.library.get_asr_model_by_name("Missing"))
        self.assertIsNone(self.library.get_asr_model_by_provider_and_model("deepgram", "nova-9"))
        self.assertIsNone(self.library.get_llm_model_by_id("MODEL-404"))
        self.assertIsNone(self.library.get_llm_model_by_name("Missing"))
        self.assertIsNone(self.library.get_llm_model_by_provider_model_id("gpt-0"))

    def test_asr_provider_and_model_must_both_match(self):
        """A model ID under a different provider isn't a match."""
        self.assertIsNone(self.library.get_asr_model_by_provider_and_model("openai", "nova-3"))


class LibraryStalenessTest(unittest.TestCase):
    """Tests for when a saved library counts as out of date."""

    def _library_aged(self, age: timedelta) -> Library:
        library = make_library()
        library.last_refreshed = datetime.now(UTC) - age
        return library

    def test_library_within_the_interval_is_fresh(self):
        """A library younger than REFRESH_INTERVAL isn't stale."""
        self.assertFalse(self._library_aged(REFRESH_INTERVAL - timedelta(minutes=1)).is_stale)

    def test_library_past_the_interval_is_stale(self):
        """A library older than REFRESH_INTERVAL is stale."""
        self.assertTrue(self._library_aged(REFRESH_INTERVAL + timedelta(minutes=1)).is_stale)

    def test_new_library_is_fresh(self):
        """A library built just now isn't stale."""
        self.assertFalse(make_library().is_stale)

    def test_missing_voices_file_is_stale(self):
        """A fresh region file with no voices file for the account loads as stale."""
        make_library().save_library()

        self.assertTrue(Library.load_library_from_file("us-1", account_id="acct").is_stale)

    def test_old_voices_beside_fresh_models_are_stale(self):
        """Refreshing only the model lists doesn't make the account's old voices fresh."""
        old = Library.build_library("us-1", [], [], [], account_id="acct")
        old.last_refreshed = datetime.now(UTC) - REFRESH_INTERVAL - timedelta(minutes=1)
        old.save_library()
        make_library().save_library()

        self.assertTrue(Library.load_library_from_file("us-1", account_id="acct").is_stale)

    def test_fresh_voices_and_models_are_fresh(self):
        """A library whose region and voices files are both new isn't stale."""
        Library.build_library("us-1", [], [], [], account_id="acct").save_library()

        self.assertFalse(Library.load_library_from_file("us-1", account_id="acct").is_stale)


class RefreshLibraryTest(unittest.TestCase):
    """Tests for Library.load_library_from_api, which fetches both lists and saves them."""

    def setUp(self):
        self.mock_asr, self.mock_llm = patch_model_lists()

    def tearDown(self):
        patch.stopall()

    def test_fetches_both_lists_for_the_region(self):
        """Both list routes are called once, for the given region."""
        Library.load_library_from_api("euw-1")

        self.mock_asr.assert_called_once_with("euw-1")
        self.mock_llm.assert_called_once_with("euw-1")

    def test_returns_and_saves_the_new_library(self):
        """The fetched library is returned and saved for its region."""
        library = Library.load_library_from_api("euw-1")

        self.assertEqual(len(library.asr_models), len(ASR_RESPONSE))
        self.assertEqual(len(library.llm_models), len(LLM_RESPONSE))
        self.assertEqual(Library.load_library_from_file("euw-1"), library)

    def test_given_api_handler_is_used_instead_of_the_default(self):
        """A caller's own handler fetches the lists, and the default isn't touched."""
        handler = MagicMock()
        handler.get_asr_models.return_value = ASR_RESPONSE[:1]
        handler.get_llm_models.return_value = []

        library = Library.load_library_from_api("euw-1", api_handler=handler)

        handler.get_asr_models.assert_called_once_with("euw-1")
        self.mock_asr.assert_not_called()
        self.assertEqual(len(library.asr_models), 1)

    def test_overwrites_an_older_saved_library(self):
        """Refreshing replaces what was saved before for that region."""
        Library.build_library("euw-1", [], [], []).save_library()

        Library.load_library_from_api("euw-1")

        self.assertEqual(len(Library.load_library_from_file("euw-1").asr_models), len(ASR_RESPONSE))


class LLMModelTest(unittest.TestCase):
    """Tests for LLMModel on its own."""

    def test_to_dict_returns_the_route_shape(self):
        """to_dict gives back the route's camelCase record, including polyaiModel."""
        self.assertEqual(
            LLMModel.from_api_response(LLM_RESPONSE[0]).to_dict(),
            {key: value for key, value in LLM_RESPONSE[0].items()},
        )

    def test_asr_to_dict_returns_the_route_shape(self):
        """ASRModel.to_dict gives back the route's record."""
        self.assertEqual(ASRModel.from_api_response(ASR_RESPONSE[0]).to_dict(), ASR_RESPONSE[0])

    def test_from_api_response_ignores_unknown_fields(self):
        """Fields the ADK doesn't use, such as polyaiModel, don't break parsing."""
        model = LLMModel.from_api_response(LLM_RESPONSE[0])

        self.assertEqual(model.name, "PolyAI Raven 3.5")


def voice(name: str = "Anne", **metadata) -> TTSVoice:
    """A TTS voice with the given metadata."""
    return TTSVoice(
        voice_id=f"VOICE-{name.lower()}",
        name=name,
        provider="ELEVEN_LABS",
        provider_voice_id="abc123",
        config={},
        metadata=metadata,
        poly_ai_voice=False,
        owner="global",
    )


class TTSVoiceTest(unittest.TestCase):
    """Tests for the fields TTSVoice reads out of a voice's metadata."""

    def test_featured_rank_must_be_a_positive_whole_number(self):
        """Only a positive int is a rank; anything else leaves the voice unranked."""
        self.assertEqual(voice(featured_rank=2).featured_rank, 2)
        for bad in (0, -1, 1.5, "1", True, None):
            with self.subTest(rank=bad):
                self.assertIsNone(voice(featured_rank=bad).featured_rank)

    def test_live_projects_defaults_to_zero(self):
        """A missing or invalid count reads as no live projects."""
        self.assertEqual(voice(live_projects=40).live_projects, 40)
        self.assertEqual(voice().live_projects, 0)
        self.assertEqual(voice(live_projects=-3).live_projects, 0)

    def test_sample_url_is_the_first_recording(self):
        """The first sample_voice entry is the recording; none gives None."""
        self.assertEqual(voice(sample_voice=["a.mp3", "b.mp3"]).sample_url, "a.mp3")
        self.assertIsNone(voice(sample_voice=[]).sample_url)

    def test_language_is_the_accent_only(self):
        """A voice's language is its accent; language_code neither overrides nor fills it in."""
        tts_voice = voice(accent="en-US", language_code="pl-PL")

        self.assertEqual(tts_voice.language, "en-US")
        self.assertTrue(tts_voice.speaks("en"))
        self.assertFalse(tts_voice.speaks("pl"))
        self.assertIsNone(voice(language_code="en-GB").language)

    def test_dev_only_and_test_voices_are_internal(self):
        """A voice marked dev_only or tagged Test, in any case, is internal."""
        self.assertTrue(voice(dev_only=True).is_internal)
        self.assertTrue(voice(tags=["Calm", " test "]).is_internal)
        self.assertFalse(voice(tags=["Calm", "Testing"]).is_internal)

    def test_display_tags_leave_out_internal_and_training_tags(self):
        """PolyVoice, Test, Live, ?, and training notes like 10h are dropped."""
        tags = ["Calm", "PolyVoice", "test", "Live", "?", "10h", "100 epochs", "Warm"]

        self.assertEqual(voice(tags=tags).display_tags, ["Calm", "Warm"])

    def test_rank_key_orders_like_agent_studio(self):
        """Ranked voices lead by rank, then most live projects, then a recording, then name."""
        voices = [
            voice("Zed", sample_voice=["z.mp3"]),
            voice("Amy"),
            voice("Bob", sample_voice=["b.mp3"]),
            voice("Popular", live_projects=40),
            voice("Second", featured_rank=2),
            voice("First", featured_rank=1, live_projects=0),
        ]

        ordered = [v.name for v in sorted(voices, key=TTSVoice.rank_key)]

        self.assertEqual(ordered, ["First", "Second", "Popular", "Bob", "Zed", "Amy"])


def voice_library(*voices: TTSVoice) -> Library:
    """A library holding only the given voices."""
    library = Library.build_library("us-1", [], [], [])
    library.tts_voices = list(voices)
    return library


def voice_in(name: str, voice_id: str, accent: str, **metadata) -> TTSVoice:
    """A voice with an ID and an accent."""
    tts_voice = voice(name, accent=accent, **metadata)
    tts_voice.voice_id = voice_id
    return tts_voice


class FindTTSVoiceTest(unittest.TestCase):
    """Tests for Library.find_tts_voice, which `voice show` and `voice play` use."""

    def setUp(self):
        self.anne = voice_in("Anne", "VOICE-anne", "en-US")
        self.pierre_fr = voice_in("Pierre", "VOICE-pierre-fr", "fr-FR")
        self.pierre_ca = voice_in("Pierre", "VOICE-pierre-ca", "fr-CA")
        self.old_anne = voice_in("Anne", "VOICE-old-anne", "en-US", archived=True)
        self.library = voice_library(self.anne, self.old_anne, self.pierre_fr, self.pierre_ca)

    def test_finds_a_voice_by_id(self):
        """A voice ID finds that voice, ignoring case and spaces."""
        self.assertIs(self.library.find_tts_voice(" voice-pierre-ca "), self.pierre_ca)

    def test_finds_a_voice_by_name(self):
        """A name finds the voice, ignoring case and spaces."""
        self.assertIs(self.library.find_tts_voice("  anne "), self.anne)

    def test_live_voice_wins_over_an_archived_one_with_the_same_name(self):
        """An archived voice sharing a live voice's name and language doesn't make it ambiguous."""
        self.assertIs(self.library.find_tts_voice("Anne"), self.anne)

    def test_archived_voice_is_found_when_no_live_voice_matches(self):
        """An archived voice is still found by name when it's the only match."""
        retired = voice_in("Retired", "VOICE-retired", "en-GB", archived=True)
        library = voice_library(retired)

        self.assertIs(library.find_tts_voice("Retired"), retired)

    def test_language_code_does_not_pick_a_voice(self):
        """A language matches the accent only, so a voice with just a language_code has none."""
        library = voice_library(voice("Anne", language_code="en-GB"))

        with self.assertRaises(ValueError):
            library.find_tts_voice("Anne", language="en")

    def test_archived_voice_is_found_by_its_id(self):
        """An ID always finds its voice, archived or not."""
        self.assertIs(self.library.find_tts_voice("VOICE-old-anne"), self.old_anne)

    def test_name_in_several_languages_lists_them(self):
        """A name used in more than one language fails, listing each language and ID."""
        with self.assertRaises(ValueError) as ctx:
            self.library.find_tts_voice("Pierre")

        message = str(ctx.exception)
        self.assertIn("fr-CA (VOICE-pierre-ca)", message)
        self.assertIn("fr-FR (VOICE-pierre-fr)", message)
        self.assertIn("--language", message)

    def test_language_picks_one_of_several(self):
        """--language chooses between voices that share a name."""
        self.assertIs(self.library.find_tts_voice("Pierre", language="fr-ca"), self.pierre_ca)

    def test_language_prefix_can_still_be_ambiguous(self):
        """A base language like fr matches both regions, so it still fails."""
        with self.assertRaises(ValueError):
            self.library.find_tts_voice("Pierre", language="fr")

    def test_unknown_name_suggests_voice_list(self):
        """A name no voice has fails and points at `voice list --name`."""
        with self.assertRaises(ValueError) as ctx:
            self.library.find_tts_voice("Nobody")

        self.assertIn('No voice called "Nobody"', str(ctx.exception))
        self.assertIn("poly library voice list --name Nobody", str(ctx.exception))

    def test_name_in_the_wrong_language_is_not_found(self):
        """A name that exists only in another language says so for the language asked."""
        with self.assertRaises(ValueError) as ctx:
            self.library.find_tts_voice("Anne", language="de")

        self.assertIn("in de", str(ctx.exception))

    def test_id_in_the_wrong_language_fails(self):
        """An ID given with a --language the voice doesn't speak fails, naming its language."""
        with self.assertRaises(ValueError) as ctx:
            self.library.find_tts_voice("VOICE-anne", language="fr")

        self.assertIn("en-US", str(ctx.exception))

    def test_empty_input_fails(self):
        """A blank name is refused."""
        with self.assertRaises(ValueError):
            self.library.find_tts_voice("  ")


VOICE_RESPONSE = {
    "id": "VOICE-1",
    "name": "Cloned CEO",
    "provider": "ELEVEN_LABS",
    "providerVoiceId": "abc123",
    "config": {"speed": 1},
    "metadata": {"accent": "en-GB"},
    "isPolyVoice": False,
    "owner": "account",
}


class TTSVoiceOwnerTest(unittest.TestCase):
    """Tests for a voice's owner: the shared library's, or the account's own."""

    def test_owner_is_read_from_the_route(self):
        """The route's owner field says whose voice it is."""
        tts_voice = TTSVoice.from_api_response(VOICE_RESPONSE)

        self.assertEqual(tts_voice.owner, "account")
        self.assertTrue(tts_voice.is_imported)

    def test_global_voice(self):
        """A global voice is neither imported nor the account's to change."""
        tts_voice = TTSVoice.from_api_response({**VOICE_RESPONSE, "owner": "global"})

        self.assertEqual(tts_voice.owner, "global")
        self.assertFalse(tts_voice.is_imported)

    def test_to_dict_returns_the_route_shape(self):
        """to_dict gives back the route's record, owner included."""
        self.assertEqual(TTSVoice.from_api_response(VOICE_RESPONSE).to_dict(), VOICE_RESPONSE)

    def test_imported_voices_rank_after_the_shared_library(self):
        """An account's own voice sorts after library voices, whatever its rank or use."""
        imported = voice("Imported", featured_rank=1, live_projects=50)
        imported.owner = "account"
        library_voice = voice("Library")

        ordered = [v.name for v in sorted([imported, library_voice], key=TTSVoice.rank_key)]

        self.assertEqual(ordered, ["Library", "Imported"])

    def test_owner_survives_saving_and_loading(self):
        """The saved voice library keeps each voice's owner."""
        Library.build_library("us-1", [], [], [VOICE_RESPONSE], account_id="acct").save_library()

        loaded = Library.load_library_from_file("us-1", account_id="acct")

        self.assertEqual(loaded.tts_voices[0].owner, "account")


class LibraryImportTest(unittest.TestCase):
    """poly.library is imported by the resources, so it mustn't import them back at load."""

    def test_each_module_imports_first_in_a_new_interpreter(self):
        """Programs that use the ADK can import any of these modules first."""
        for module in ("poly.library", "poly.resources", "poly.project"):
            with self.subTest(module):
                result = subprocess.run(
                    [sys.executable, "-c", f"import {module}"], capture_output=True, text=True
                )

                self.assertEqual(result.returncode, 0, result.stderr)
