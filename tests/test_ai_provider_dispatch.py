"""Covers the single provider seam every LLM call now goes through.

There used to be two copies of the dispatch ladder -- one in ai_handler, one
inlined in ai_evaluation.generate_proactive_text -- and they had drifted: the
second built its own Gemini client, and reported provider failures as the
reply text, so a bad API key was delivered to the player as the wording of a
war declaration. Folding them left one function to stub, which is what makes
the director and negotiation phases testable without a network.

Nothing here touches the network. The guard in setUp makes that a hard failure
rather than a slow test.
"""

import asyncio
import json
import unittest
from unittest import mock


import data.constants as c
from data import queries
from data.ai_providers import PROVIDERS
from data.io import settings_schema
from map_logic.ai import ai_evaluation, ai_handler, ai_prompts, ai_settings


class NoNetworkTestCase(unittest.TestCase):
    """Fails loudly if anything under test reaches for a socket."""

    def setUp(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("test attempted a real network call")

        self._patches = []
        if ai_handler.requests is not None:
            self._patch(ai_handler, "_session", forbidden)

    def _patch(self, module, name, value):
        original = getattr(module, name)
        self._patches.append((module, name, original))
        setattr(module, name, value)
        self.addCleanup(lambda: setattr(module, name, original))


class DispatchTests(NoNetworkTestCase):
    def stub_calls(self, result):
        """Points every provider branch at one recorded fake."""
        seen = {}

        async def fake(*args, **kwargs):
            seen["turn_id"] = kwargs.get("turn_id", args[-1] if args else None)
            return result

        for name in ("call_ollama", "call_openai_compatible", "call_claude", "call_gemini"):
            self._patch(ai_handler, name, fake)
        return seen

    def test_each_mode_reaches_its_own_provider(self):
        picked = []

        def tag(name):
            async def fake(*args, **kwargs):
                picked.append(name)
                return {"message": "hi"}
            return fake

        for name in ("call_ollama", "call_openai_compatible", "call_claude", "call_gemini"):
            self._patch(ai_handler, name, tag(name))

        for mode, expected in (("OLLAMA", "call_ollama"),
                               ("CHATGPT", "call_openai_compatible"),
                               ("DEEPSEEK", "call_openai_compatible"),
                               ("KIMI", "call_openai_compatible"),
                               ("OPENROUTER", "call_openai_compatible"),
                               ("CUSTOM", "call_openai_compatible"),
                               ("CLAUDE", "call_claude"),
                               ("GEMINI", "call_gemini")):
            picked.clear()
            asyncio.run(ai_handler._call_provider(mode, "sys", "user", None))
            self.assertEqual(picked, [expected], mode)

    def test_an_unknown_mode_falls_through_to_gemini(self):
        """Gemini is the else-branch, so a mode from a newer build or a mod
        still gets an answer instead of raising."""
        picked = []

        async def gemini(*args, **kwargs):
            picked.append("gemini")
            return {"message": "hi"}
        self._patch(ai_handler, "call_gemini", gemini)
        asyncio.run(ai_handler._call_provider("SOMETHING_NEW", "sys", "user", None))
        self.assertEqual(picked, ["gemini"])

    def test_raw_returns_the_provider_dict_untouched(self):
        payload = {"message": "text", "action": "WAR_DECLARATION", "opinion_change": -5}
        self.stub_calls(payload)
        self.assertIs(asyncio.run(ai_handler._run_provider("CLAUDE", "s", "u", None, "canned", raw=True)),
                      payload)

    def test_raw_returns_none_when_the_request_was_abandoned(self):
        self.stub_calls(None)
        self.assertIsNone(asyncio.run(ai_handler._run_provider("CLAUDE", "s", "u", None, "canned", raw=True)))

    def test_a_reply_carries_the_action_fields_through(self):
        self.stub_calls({"message": "we refuse", "action": "PEACE_TREATY",
                         "action_target": "Borland", "opinion_change": "-7"})
        reply = asyncio.run(ai_handler._run_provider("CLAUDE", "s", "u", None, "canned", accepted=False))
        self.assertEqual(reply["accepted"], False)
        self.assertEqual(reply["message"], "we refuse")
        self.assertEqual(reply["action"], "PEACE_TREATY")
        self.assertEqual(reply["action_target"], "Borland")
        self.assertEqual(reply["opinion_change"], -7, "coerced to int on every branch")

    def test_an_abandoned_request_uses_the_canned_line_on_every_provider(self):
        """The Ollama branch used to answer with its own "OLLAMA ERROR: No
        response" here, so pressing Force Skip put an error string in front of
        the player dressed as a diplomatic cable."""
        self.stub_calls(None)
        for mode in ("OLLAMA", "CHATGPT", "CLAUDE", "GEMINI", "DEEPSEEK", "KIMI", "OPENROUTER",
                     "CUSTOM"):
            reply = asyncio.run(ai_handler._run_provider(mode, "s", "u", None, "we accept.", accepted=True))
            self.assertEqual(reply["message"], "we accept.", mode)
            self.assertEqual(reply["accepted"], True, mode)

    def test_a_reply_missing_its_message_field_says_so(self):
        self.stub_calls({"action": "NONE"})
        reply = asyncio.run(ai_handler._run_provider("KIMI", "s", "u", None, "canned"))
        self.assertIn("KIMI", reply["message"])


class OpenRouterProviderTests(NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self._patch(ai_handler, "FORCE_SKIP", False)

    def test_openrouter_request_uses_saved_key_and_editable_model(self):
        for model in (settings_schema.defaults()["openrouter_model"], "vendor/test-chat-model"):
            with self.subTest(model=model):
                session = mock.Mock()
                session.post.return_value.status_code = 200
                session.post.return_value.json.return_value = {
                    "choices": [{"message": {"content": '{"message":"We agree.","accepted":true}'}}]}
                with mock.patch.object(ai_handler, "_session", return_value=session), \
                        mock.patch.object(queries, "get_settings", return_value={
                            "openrouter_api_key": "test-key", "openrouter_model": model}):
                    result = asyncio.run(ai_handler._dispatch("OPENROUTER", "system", "world", None))
                self.assertEqual(result, {"message": "We agree.", "accepted": True})
                args, kwargs = session.post.call_args
                self.assertEqual(args, (PROVIDERS["OPENROUTER"].chat_url,))
                self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key")
                self.assertEqual(kwargs["json"]["model"], model)
                self.assertEqual(kwargs["json"]["messages"], [
                    {"role": "user", "content": "world\n\nsystem"}])

    def test_legacy_provider_and_settings_dispatch_to_openrouter(self):
        for mode in ("LING", "OPENROUTER"):
            with self.subTest(mode=mode), mock.patch.object(queries, "get_settings", return_value={
                    "ai_mode": "LING", "ling_api_key": "old-key", "ling_model": "vendor/old-model"}), \
                    mock.patch.object(ai_handler, "call_openai_compatible") as call:
                self.assertEqual(ai_settings.get_ai_mode(), "OPENROUTER")
                asyncio.run(ai_handler._dispatch(mode, "system", "world", None))
                call.assert_called_once_with(PROVIDERS["OPENROUTER"].chat_url, "old-key", "vendor/old-model",
                                             "system", "world", None)

    def test_current_provider_keys_win_over_legacy_values(self):
        with mock.patch.object(queries, "get_settings", return_value={
                "ling_api_key": "old-key", "ling_model": "vendor/old-model",
                "openrouter_api_key": "", "openrouter_model": "vendor/current-model"}), \
                mock.patch.object(ai_handler, "call_openai_compatible") as call:
            asyncio.run(ai_handler._dispatch("OPENROUTER", "s", "u", None))
        call.assert_called_once_with(PROVIDERS["OPENROUTER"].chat_url, "", "vendor/current-model", "s", "u", None)

    def test_ollama_reads_legacy_url_and_respects_current_empty_url(self):
        with mock.patch.object(queries, "get_settings", return_value={"ollama_api_key": "http://old/api/chat"}):
            self.assertEqual(ai_settings.get_ollama_url(), "http://old/api/chat")
        with mock.patch.object(queries, "get_settings", return_value={
                "ollama_api_key": "http://old/api/chat", "ollama_base_url": ""}):
            self.assertEqual(ai_settings.get_ollama_url(), "http://localhost:11434/api/chat")

    def test_legacy_settings_supply_default_model_and_empty_key(self):
        with mock.patch.object(queries, "get_settings", return_value={}), \
                mock.patch.object(ai_handler, "call_openai_compatible") as call:
            asyncio.run(ai_handler._dispatch("OPENROUTER", "system", "world", None))
        call.assert_called_once_with(PROVIDERS["OPENROUTER"].chat_url, "", settings_schema.defaults()["openrouter_model"],
                                     "system", "world", None)

    def test_legacy_local_ling_url_cannot_redirect_hosted_requests(self):
        with mock.patch.object(queries, "get_settings", return_value={
                "ling_base_url": "http://localhost:11434/v1", "openrouter_api_key": "test-key"}), \
                mock.patch.object(ai_handler, "call_openai_compatible") as call:
            asyncio.run(ai_handler._dispatch("OPENROUTER", "s", "u", None))
        call.assert_called_once_with(PROVIDERS["OPENROUTER"].chat_url, "test-key", settings_schema.defaults()["openrouter_model"], "s", "u", None)

    def test_skip_and_stale_turn_prevent_openrouter_requests(self):
        self.assertIsNone(asyncio.run(ai_handler._dispatch("OPENROUTER", "s", "u", ai_handler.CURRENT_TURN_ID - 1)))
        ai_handler.FORCE_SKIP = True
        self.assertIsNone(asyncio.run(ai_handler._dispatch("OPENROUTER", "s", "u", None)))

    def test_http_failure_and_invalid_json_use_shared_handling(self):
        session = mock.Mock()
        with mock.patch.object(ai_handler, "_session", return_value=session):
            session.post.return_value.status_code = 401
            session.post.return_value.text = "invalid API key"
            failed = asyncio.run(ai_handler._dispatch("OPENROUTER", "s", "u", None))
            self.assertTrue(failed["error"])
            self.assertIn("401", failed["message"])
            session.post.return_value.status_code = 200
            session.post.return_value.json.return_value = {
                "choices": [{"message": {"content": "plain reply"}}]}
            self.assertEqual(asyncio.run(ai_handler._dispatch("OPENROUTER", "s", "u", None)), {"message": "plain reply"})


class ReplyParsingTests(unittest.TestCase):
    def test_json_code_blocks_preserve_action_fields(self):
        payload = '{"message":"Ready","accepted":true,"action":"NONE"}'
        expected = {"message": "Ready", "accepted": True, "action": "NONE"}
        for wrapper in ("```json\n{}\n```", "```\n{}\n```", "  ```JSON\r\n{}\r\n```  "):
            with self.subTest(wrapper=wrapper):
                self.assertEqual(ai_handler._parse_reply_json(wrapper.format(payload)), expected)

    def test_invalid_json_keeps_the_original_fallback_text(self):
        """Flagged as an error, so a letter or proactive line drops it rather
        than sending "JSON ERROR: ..." as a leader's words."""
        for reply in (" ```json\nnot json\n``` ", '{"message":', "[{"):
            with self.subTest(reply=reply):
                self.assertEqual(ai_handler._parse_reply_json(reply, lambda text: "JSON ERROR: " + text),
                                 {"message": "JSON ERROR: " + reply, "error": True, "invalid_json": True})

    def test_invalid_json_without_a_fallback_is_plain_text(self):
        """A hosted model that answers in prose still said something usable."""
        self.assertEqual(ai_handler._parse_reply_json("ordinary text"),
                         {"message": "ordinary text"})

    def test_plain_text_stays_usable_on_json_providers(self):
        for words in ("[Royal Decree] Only in Ohio!", "010101", "101010"):
            with self.subTest(words=words):
                self.assertEqual(ai_handler._parse_reply_json(words, str), {"message": words})


class ProviderErrorTests(NoNetworkTestCase):
    """Provider failures stay visible on a proposal and stay out of flavour text."""

    def test_provider_error_is_flagged(self):
        err = ai_handler._provider_error("HTTP ERROR 401: bad key")
        self.assertTrue(err["error"])
        self.assertIn("401", err["message"])

    def test_a_proposal_still_shows_the_error(self):
        """How a player finds out their API key is wrong."""
        self._patch(ai_handler, "call_claude",
                    mock.AsyncMock(return_value=ai_handler._provider_error("HTTP ERROR 401: bad key")))
        reply = asyncio.run(ai_handler._run_provider("CLAUDE", "s", "u", None, "canned", accepted=True))
        self.assertIn("401", reply["message"])

    def test_proactive_text_drops_the_error_and_takes_the_fallback(self):
        """A proactive one-liner has no verdict riding on it, so an error there
        is pure noise -- returning None makes the caller use its canned line."""
        self._patch(ai_handler, "_run_provider",
                    mock.AsyncMock(return_value=ai_handler._provider_error("API ERROR: boom")))
        self.assertIsNone(self._generate_proactive())

    def test_proactive_text_returns_the_message_on_success(self):
        self._patch(ai_handler, "_run_provider", mock.AsyncMock(return_value={"message": "Prepare yourselves."}))
        self.assertEqual(self._generate_proactive(), "Prepare yourselves.")

    def test_proactive_text_returns_none_when_abandoned(self):
        self._patch(ai_handler, "_run_provider", mock.AsyncMock(return_value=None))
        self.assertIsNone(self._generate_proactive())

    def test_proactive_text_delivers_bracketed_words(self):
        self._patch(ai_handler, "_run_provider",
                    mock.AsyncMock(return_value={"message": "We offer [insert resource]."}))
        self.assertEqual(self._generate_proactive(), "We offer [insert resource].")

    def _generate_proactive(self):
        """Runs generate_proactive_text with the canned-reply gate forced open."""
        self._patch(ai_evaluation, "_use_canned_reply", lambda *a, **k: False)
        nation_data = {"Avaria": {"manpower": 1, "materials": 1, "inbox": []},
                       "Borland": {}}
        return asyncio.run(ai_evaluation.generate_proactive_text(
            nation_data, ["Avaria", "Borland"], "Avaria", "Borland",
            "declaring war", human_players=[], turn_id=None))


class ReplyWordsTests(NoNetworkTestCase):
    """Proposal and message replies drop words no leader writes, and keep the decision."""

    COUNTRIES = {"Avaria": {"manpower": 1, "materials": 1, "inbox": []}, "Borland": {}}

    def canned(self):
        return "Canned line."

    def reply(self, result, accepted=None):
        return ai_evaluation._model_reply(result, "CLAUDE", self.canned, "Avaria",
                                          self.COUNTRIES, accepted)

    def test_bracketed_words_and_the_decision_are_kept(self):
        answer = self.reply({"message": "We accept your [insert resource].",
                             "action": "PEACE_TREATY", "opinion_change": 5}, accepted=False)
        self.assertEqual((answer["message"], answer["llm"]), ("We accept your [insert resource].", True))
        self.assertEqual((answer["action"], answer["opinion_change"], answer["accepted"]),
                         ("PEACE_TREATY", 5, False))

    def test_third_person_words_are_kept(self):
        self.assertEqual(self.reply({"message": "Avaria accepts your offer."})["message"],
                         "Avaria accepts your offer.")

    def test_good_words_are_kept_and_marked_as_the_models(self):
        answer = self.reply({"message": "We accept your offer."})
        self.assertEqual((answer["message"], answer["llm"]), ("We accept your offer.", True))

    def test_provider_error_is_recorded_separately_from_the_message(self):
        answer = self.reply(ai_handler._provider_error("HTTP ERROR 401: bad key"))
        self.assertEqual(answer["message"], "Canned line.")
        self.assertIn("provider", answer["llm_diagnostic"])
        self.assertFalse(answer["llm"])

    def test_an_abandoned_call_takes_the_canned_line(self):
        self.assertEqual(self.reply(None, accepted=True)["message"], "Canned line.")

    def test_an_abandoned_refusal_does_not_say_it_accepts(self):
        """The no-answer path used to answer "We accept" for every verdict."""
        from map_logic.ai.ai_evaluation import Verdict
        self._patch(ai_evaluation, "_use_canned_reply", lambda *a, **k: False)
        self._patch(ai_evaluation, "evaluate_verdict",
                    lambda *a, **k: Verdict(False, 1.0, "no"))
        self._patch(ai_handler, "_run_provider", mock.AsyncMock(return_value=None))
        seen = {}

        def canned(*args, verdict=None, **kwargs):
            seen["verdict"] = verdict
            return {"message": "We refuse.", "accepted": verdict.accepted}
        self._patch(ai_evaluation, "canned_verdict_reply", canned)
        answer = asyncio.run(ai_evaluation.evaluate_diplomatic_proposal(
            dict(self.COUNTRIES), {}, ["Avaria", "Borland"], "Avaria", "Borland", "TRADE",
            human_players=[], turn_id=None))
        self.assertEqual((answer["message"], answer["accepted"]), ("We refuse.", False))
        self.assertFalse(seen["verdict"].accepted)

    def test_a_message_reply_with_brackets_is_kept(self):
        self._patch(ai_evaluation, "_use_canned_reply", lambda *a, **k: False)
        self._patch(ai_handler, "_run_provider",
                    mock.AsyncMock(return_value={"message": "Dear {country}, hello.", "opinion_change": 3}))
        answer = asyncio.run(ai_evaluation.process_custom_message(
            dict(self.COUNTRIES), ["Avaria", "Borland"], "Avaria", "Borland", "Hello.",
            human_players=["Borland"], turn_id=None))
        self.assertEqual(answer["message"], "Dear {country}, hello.")
        self.assertTrue(answer["llm"])
        self.assertEqual(answer["opinion_change"], 3)


class OllamaTests(NoNetworkTestCase):
    """call_ollama against a fake connection, so nothing opens a socket."""

    def setUp(self):
        super().setUp()
        self._patch(ai_handler, "FORCE_SKIP", False)
        # call_ollama records each model it uses. A record left behind would make
        # a later test that quits the game send a real unload request.
        self._patch(ai_handler, "_OLLAMA_MODELS_USED", set())
        settings = mock.patch.object(queries, "get_settings", return_value={})
        settings.start()
        self.addCleanup(settings.stop)
        self.sent = {}

    def connect(self, fail=None, status=200, body=b"", lines=()):
        sent = self.sent

        class Response:
            def __init__(self):
                self.status = status
                self.lines = list(lines)

            def read(self):
                return body

            def readline(self):
                sent["reads"] = sent.get("reads", 0) + 1
                return self.lines.pop(0) if self.lines else b""

        class Connection:
            sock = None

            def __init__(self, *args, **kwargs):
                sent["timeout"] = kwargs["timeout"]

            def request(self, method, path, body=None, headers=None):
                sent["payload"] = json.loads(body)
                if fail:
                    raise fail

            def getresponse(self):
                return Response()

            def close(self):
                pass

        patcher = mock.patch.object(ai_handler.http.client, "HTTPConnection", Connection)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def chunk(text):
        return (json.dumps({"message": {"content": text}}) + "\n").encode("utf-8")

    def test_an_unreachable_server_is_a_provider_error(self):
        """Unflagged, this text became a leader's words and a proactive cable."""
        self.connect(fail=ConnectionRefusedError("refused"))
        result = asyncio.run(ai_handler.call_ollama("s", "u"))
        self.assertTrue(result["error"])
        self.assertTrue(result["message"].startswith("OLLAMA ERROR"))

    def test_an_http_failure_is_a_provider_error(self):
        self.connect(status=500, body=b'{"error": "model not found"}')
        result = asyncio.run(ai_handler.call_ollama("s", "u"))
        self.assertTrue(result["error"])
        self.assertIn("model not found", result["message"])

    def test_mangled_output_is_a_provider_error(self):
        self.connect(lines=[self.chunk('{"message":')])
        result = asyncio.run(ai_handler.call_ollama("s", "u"))
        self.assertTrue(result["error"])
        self.assertTrue(result["invalid_json"])

    def test_a_good_reply_is_parsed(self):
        self.connect(lines=[self.chunk('{"message": '), self.chunk('"We agree."}')])
        self.assertEqual(asyncio.run(ai_handler.call_ollama("s", "u")), {"message": "We agree."})

    def test_ollama_has_no_game_timeout_or_output_cap(self):
        self.connect(lines=[self.chunk('{"message": "ok"}')])
        asyncio.run(ai_handler.call_ollama("system", "world"))
        self.assertIsNone(self.sent["timeout"])
        self.assertEqual(self.sent["payload"]["options"], {"num_predict": -1})
        self.assertEqual(self.sent["payload"]["messages"],
                         [{"role": "user", "content": "world\n\nsystem"}])

    def test_every_request_keeps_the_model_loaded(self):
        """With Ollama's five-minute default, a long planning phase unloads the
        model and the next AI phase reads the whole world again."""
        self.connect(lines=[self.chunk('{"message": "ok"}')])
        asyncio.run(ai_handler.call_ollama("s", "u"))
        self.assertEqual(self.sent["payload"]["keep_alive"], ai_handler.OLLAMA_KEEP_ALIVE)

    @unittest.skipIf(ai_handler.requests is None, "the web build does not unload models")
    def test_quitting_unloads_each_model_the_game_used(self):
        """Ollama is its own program: closing the game alone leaves the model
        holding its memory until keep_alive runs out."""
        for model in ("model-one", "model-two"):
            self._patch(ai_settings, "get_model", lambda mode, m=model: m)
            self.connect(lines=[self.chunk('{"message": "ok"}')])
            asyncio.run(ai_handler.call_ollama("s", "u"))
        with mock.patch.object(ai_handler.requests, "post") as post:
            ai_handler.unload_ollama_models()
        unloaded = sorted(call.kwargs["json"]["model"] for call in post.call_args_list)
        self.assertEqual(unloaded, ["model-one", "model-two"])
        for call in post.call_args_list:
            self.assertTrue(call.args[0].endswith("/api/generate"))
            self.assertEqual(call.kwargs["json"]["keep_alive"], 0)
        self.assertEqual(ai_handler._OLLAMA_MODELS_USED, set())

    @unittest.skipIf(ai_handler.requests is None, "the web build does not unload models")
    def test_quitting_without_ollama_running_does_not_fail(self):
        self._patch(ai_handler, "_OLLAMA_MODELS_USED", {("http://localhost:11434/api/chat", "llama3")})
        with mock.patch.object(ai_handler.requests, "post",
                               side_effect=ai_handler.requests.ConnectionError("refused")):
            ai_handler.unload_ollama_models()

    def test_quitting_without_using_ollama_sends_nothing(self):
        self._patch(ai_handler, "_unload_ollama_model",
                    lambda *a: self.fail("unloaded a model the game never used"))
        ai_handler.unload_ollama_models()

    def test_a_schema_becomes_the_format_of_a_listed_model(self):
        schema = {"type": "object", "properties": {"message": {"type": "string"}}}
        listed = ai_handler.OLLAMA_JSON_SUPPORTED_MODELS[0]
        self._patch(ai_settings, "get_model", lambda mode: listed)
        for sent_schema, expected in ((schema, schema), (None, "json")):
            with self.subTest(schema=sent_schema):
                self.connect(lines=[self.chunk('{"message": "ok"}')])
                asyncio.run(ai_handler.call_ollama("s", "u", schema=sent_schema))
                self.assertEqual(self.sent["payload"]["format"], expected)

    def test_an_unlisted_model_gets_no_format(self):
        self._patch(ai_settings, "get_model", lambda mode: "unlisted-model")
        self.connect(lines=[self.chunk('{"message": "ok"}')])
        asyncio.run(ai_handler.call_ollama("s", "u", schema={"type": "object"}))
        self.assertNotIn("format", self.sent["payload"])

    def test_repetition_does_not_end_the_stream(self):
        message = "Only in Ohio! " * 400
        lines = [self.chunk('{"message": "')] + [self.chunk("Only in Ohio! ")] * 400 + [self.chunk('"}')]
        self.connect(lines=lines)
        self.assertEqual(asyncio.run(ai_handler.call_ollama("s", "u"))["message"], message)

    def test_a_long_ordinary_reply_is_not_stopped(self):
        letters = [{"to": f"Country{i}", "text": f"Letter {i}: our position on the border "
                    f"has not changed since the {i}th of the month, and we expect an answer."}
                   for i in range(12)]
        reply = json.dumps({"letters": letters, "opinions": {}, "notebook": "Watch the east."},
                           indent=4)
        self.connect(lines=[self.chunk(reply[i:i + 7]) for i in range(0, len(reply), 7)])
        self.assertEqual(asyncio.run(ai_handler.call_ollama("s", "u"))["letters"], letters)


class ReplySchemaTests(NoNetworkTestCase):
    """The schemas Ollama enforces must agree with what the game can perform."""

    def test_reply_actions_are_the_actions_the_game_performs(self):
        from map_logic.diplomacy import ai_reply_handling
        self.assertEqual(set(ai_prompts.REPLY_ACTIONS) - {"NONE"},
                         set(ai_reply_handling._RETALIATION_HANDLERS))
        rules = ai_prompts.action_rules_and_schema("proposal", "hint")
        for action in ai_prompts.REPLY_ACTIONS:
            self.assertIn(f"'{action}'", rules)

    def test_the_reply_schema_names_only_real_targets(self):
        schema = ai_prompts.reply_schema(["Borland", "Avaria"])
        for field in ("action_target", "follow_up_target"):
            self.assertEqual(schema["properties"][field]["enum"], ["NONE", "Avaria", "Borland"])
        self.assertEqual(schema["properties"]["opinion_change"]["maximum"], c.AI_OPINION_CHANGE_MAX)
        self.assertNotIn("accepted", schema["properties"])
        self.assertIn("accepted", ai_prompts.reply_schema(["Avaria"], decides=True)["required"])

    def test_only_ollama_receives_the_schema(self):
        seen = {}

        async def ollama(*args, **kwargs):
            seen.update(kwargs)
            return {"message": "hi"}
        self._patch(ai_handler, "call_ollama", ollama)
        asyncio.run(ai_handler._run_provider("OLLAMA", "s", "u", None, "canned", schema={"type": "object"}))
        self.assertEqual(seen["schema"], {"type": "object"})

    def test_a_custom_message_reply_sends_its_schema(self):
        self._patch(ai_evaluation, "_use_canned_reply", lambda *a, **k: False)
        seen = {}

        async def run(*args, **kwargs):
            seen.update(kwargs)
            return {"message": "hi"}
        self._patch(ai_handler, "_run_provider", run)
        nation_data = {"Avaria": {"manpower": 1, "materials": 1, "inbox": []}, "Borland": {}}
        asyncio.run(ai_evaluation.process_custom_message(nation_data, ["Avaria", "Borland"], "Avaria",
                                             "Borland", "Hello.", human_players=["Borland"]))
        self.assertEqual(seen["schema"], ai_prompts.reply_schema(["Avaria", "Borland"]))


class ClaudeTests(NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self._patch(ai_handler, "FORCE_SKIP", False)

    def world_prompt(self):
        nation_data = {"Avaria": {"manpower": 1, "materials": 1}, "Borland": {}}
        context = ai_evaluation.get_world_context(
            nation_data, {"Avaria", "Borland"}, "Avaria", current_date="1 May, 1939 AD")
        return ai_handler._combined_prompt("instructions", f"{context}\nChoose.")

    def send(self, events):
        session = mock.Mock()
        session.get.return_value.json.return_value = {"max_tokens": 64000}
        response = mock.MagicMock()
        response.status_code = 200
        response.__enter__.return_value = response
        response.iter_lines.return_value = [
            b"data: " + json.dumps(event).encode() for event in events]
        session.post.return_value = response
        self._patch(ai_handler, "_CLAUDE_MODEL_LIMITS", {})
        self._patch(ai_handler, "_session", lambda: session)
        result = asyncio.run(ai_handler.call_claude("key", "model", "instructions", "world"))
        self.assertIsNone(session.get.call_args.kwargs["timeout"])
        self.assertIsNone(session.post.call_args.kwargs["timeout"])
        self.assertTrue(session.post.call_args.kwargs["stream"])
        return result, session.post.call_args.kwargs["json"]

    def test_the_shared_world_is_cached_separately(self):
        """Claude caches only up to a marked block, so the part every country
        shares has to end exactly where the per-country part begins."""
        prompt = self.world_prompt()
        blocks = ai_handler._claude_content(prompt)
        self.assertEqual(blocks[0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("cache_control", blocks[1])
        self.assertNotIn("You are the leader of Avaria", blocks[0]["text"])
        self.assertIn("Current Date: 1 May, 1939 AD", blocks[0]["text"])
        self.assertTrue(blocks[1]["text"].startswith(ai_prompts.SHARED_CONTEXT_END))
        self.assertEqual("".join(block["text"] for block in blocks), prompt)

    def test_a_prompt_without_the_world_is_plain_text(self):
        self.assertEqual(ai_handler._claude_content("just a task"), "just a task")

    def test_the_text_stream_uses_the_models_reported_limit(self):
        result, payload = self.send([
            {"delta": {"type": "thinking_delta", "thinking": "private"}},
            {"delta": {"type": "text_delta", "text": '{"message": '}},
            {"delta": {"type": "text_delta", "text": '"We agree."}'}}])
        self.assertEqual(result, {"message": "We agree."})
        self.assertEqual(payload["max_tokens"], 64000)
        self.assertNotIn("system", payload, "the instructions belong after the world")

    def test_a_stream_without_text_cannot_supply_a_message(self):
        result, _payload = self.send([])
        self.assertFalse(ai_prompts.usable_message_text(result.get("message")))


class CustomProviderTests(NoNetworkTestCase):
    """Custom is any OpenAI-style server at the player's URL, such as a local
    llama-server or a model app on a phone."""

    def setUp(self):
        super().setUp()
        self._patch(ai_handler, "FORCE_SKIP", False)

    def send(self, settings):
        session = mock.Mock()
        session.post.return_value.status_code = 200
        session.post.return_value.json.return_value = {
            "choices": [{"message": {"content": '{"message": "Agreed."}'}}]}
        with mock.patch.object(ai_handler, "_session", return_value=session), \
                mock.patch.object(queries, "get_settings", return_value=settings):
            result = asyncio.run(ai_handler._dispatch("CUSTOM", "system", "world", None))
        return result, session.post

    def test_a_server_without_a_key_gets_no_authorization(self):
        result, post = self.send({"custom_base_url": "http://localhost:8080/v1",
                                  "custom_model": "qwen-test"})
        self.assertEqual(result, {"message": "Agreed."})
        args, kwargs = post.call_args
        self.assertEqual(args, ("http://localhost:8080/v1/chat/completions",))
        self.assertNotIn("Authorization", kwargs["headers"])
        self.assertEqual(kwargs["json"]["model"], "qwen-test")

    def test_a_key_is_sent_when_the_player_sets_one(self):
        _result, post = self.send({"custom_base_url": "https://example.invalid/v1",
                                   "custom_api_key": "test-key"})
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer test-key")

    def test_a_key_is_not_sent_over_plain_http_to_another_computer(self):
        for url in ("http://192.168.1.5:8080/v1", "http://example.invalid/v1"):
            with self.subTest(url=url):
                result, post = self.send({"custom_base_url": url, "custom_api_key": "test-key"})
                self.assertTrue(result["error"])
                self.assertIn("https://", result["message"])
                post.assert_not_called()

    def test_a_key_is_sent_over_plain_http_to_this_computer(self):
        for url in ("http://localhost:8080/v1", "http://127.0.0.1:8080/v1", "http://[::1]:8080/v1"):
            with self.subTest(url=url):
                _result, post = self.send({"custom_base_url": url, "custom_api_key": "test-key"})
                self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer test-key")

    def test_no_url_is_a_provider_error_and_sends_nothing(self):
        result, post = self.send({})
        self.assertTrue(result["error"])
        self.assertIn("URL", result["message"])
        post.assert_not_called()


class GeminiTests(NoNetworkTestCase):
    def test_the_rest_request_and_the_reply_text(self):
        """Thought parts are the model's reasoning, not its reply."""
        self._patch(ai_handler, "FORCE_SKIP", False)
        session = mock.Mock()
        session.post.return_value.status_code = 200
        session.post.return_value.json.return_value = {"candidates": [{"content": {"parts": [
            {"text": "Let me think.", "thought": True},
            {"text": '{"message": '}, {"text": '"We agree."}'}]}}]}
        with mock.patch.object(ai_handler, "_session", return_value=session), \
                mock.patch.object(queries, "get_settings", return_value={
                    "gemini_api_key": "test-key", "gemini_model": "gemini-test"}):
            result = asyncio.run(ai_handler.call_gemini("system", "world"))
        self.assertEqual(result, {"message": "We agree."})
        args, kwargs = session.post.call_args
        self.assertEqual(args, (ai_handler.GEMINI_API_URL.format(model="gemini-test"),))
        self.assertEqual(kwargs["headers"]["x-goog-api-key"], "test-key")
        self.assertEqual(kwargs["json"], {
            "contents": [{"role": "user", "parts": [{"text": "world\n\nsystem"}]}],
            "generationConfig": {"responseMimeType": "application/json"}})


class BrowserTransportTests(NoNetworkTestCase):
    """On web and Android, each request goes through browser_fetch_text."""

    URL = "https://example.invalid/v1/chat/completions"

    def setUp(self):
        super().setUp()
        for name, value in (("FORCE_SKIP", False), ("IS_WEB", True), ("_CLAUDE_MODEL_LIMITS", {}),
                            ("_BROWSER_REQUESTS", set()), ("_OLLAMA_MODELS_USED", set())):
            self._patch(ai_handler, name, value)
        self.sent = []

    def fetch(self, *replies):
        replies = list(replies)

        async def fake(url, *, method, headers, body, timeout):
            self.sent.append({"url": url, "method": method, "headers": headers, "timeout": timeout,
                              "body": None if body is None else json.loads(body)})
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        self._patch(ai_handler, "browser_fetch_text", fake)

    def test_claude_sends_the_browser_header_and_reads_the_whole_stream(self):
        stream = "\n".join("data: " + json.dumps(event) for event in (
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": '{"message": '}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": '"We agree."}'}},
            {"type": "message_stop"}))
        self.fetch((200, json.dumps({"max_tokens": 64000})), (200, stream))
        result = asyncio.run(ai_handler.call_claude("key", "model", "system", "world"))
        self.assertEqual(result, {"message": "We agree."})
        self.assertEqual([request["method"] for request in self.sent], ["GET", "POST"])
        for request in self.sent:
            self.assertEqual(request["headers"]["anthropic-dangerous-direct-browser-access"], "true")
            self.assertIsNone(request["timeout"], "a model can take minutes to answer")
        self.assertIsNone(self.sent[0]["body"])
        self.assertEqual(self.sent[1]["body"]["max_tokens"], 64000)

    def test_an_http_failure_is_a_provider_error(self):
        self.fetch((401, "invalid API key"))
        result = asyncio.run(ai_handler.call_openai_compatible(self.URL, "key", "model", "s", "u"))
        self.assertTrue(result["error"])
        self.assertIn("401", result["message"])

    def test_a_request_the_browser_refuses_is_a_provider_error(self):
        """What a server without CORS permission looks like from the game."""
        self.fetch(OSError("Failed to fetch"))
        result = asyncio.run(ai_handler.call_openai_compatible(self.URL, "key", "model", "s", "u"))
        self.assertTrue(result["error"])
        self.assertIn("Failed to fetch", result["message"])

    def test_ollama_reads_its_stream_from_the_whole_reply(self):
        lines = ({"message": {"content": '{"message": '}},
                 {"message": {"content": '"We agree."}'}, "done": True})
        self.fetch((200, "\n".join(json.dumps(line) for line in lines)))
        with mock.patch.object(queries, "get_settings", return_value={}):
            result = asyncio.run(ai_handler.call_ollama("system", "world"))
        self.assertEqual(result, {"message": "We agree."})
        self.assertEqual(self.sent[0]["url"], "http://localhost:11434/api/chat")
        self.assertTrue(self.sent[0]["body"]["stream"])

    def hold(self, scenario):
        """Runs scenario(call) while one request waits in the browser forever."""
        async def run():
            started = asyncio.Event()

            async def waiting(*args, **kwargs):
                started.set()
                await asyncio.Event().wait()
            self._patch(ai_handler, "browser_fetch_text", waiting)
            call = asyncio.ensure_future(
                ai_handler.call_openai_compatible(self.URL, "key", "model", "s", "u"))
            await started.wait()
            self.assertEqual(len(ai_handler._BROWSER_REQUESTS), 1)
            return await scenario(call)
        result = asyncio.run(run())
        self.assertEqual(ai_handler._BROWSER_REQUESTS, set())
        return result

    def test_an_abort_stops_a_request_that_is_out(self):
        async def abort(call):
            ai_handler.abort_active_requests()
            return await call
        result = self.hold(abort)
        self.assertTrue(result["error"], "a stopped request is a failure, as a closed socket is")

    def test_a_cancelled_job_stays_cancelled(self):
        """A batch cancels the jobs it gives up on. That must not turn into a reply."""
        async def cancel(call):
            call.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await call
            return call
        self.assertTrue(self.hold(cancel).cancelled())


class HostedAbortTests(unittest.TestCase):
    """Abandoned hosted requests used to run, billed, for up to two minutes."""

    def setUp(self):
        for name, value in (("_HOSTED_CONNECTIONS", ai_handler.weakref.WeakSet()),
                            ("ACTIVE_OLLAMA_CONNECTIONS", [])):
            original = getattr(ai_handler, name)
            setattr(ai_handler, name, value)
            self.addCleanup(setattr, ai_handler, name, original)

    @unittest.skipIf(ai_handler.requests is None, "the web build has no requests session")
    def test_the_session_records_each_connection_it_opens(self):
        adapter = ai_handler._TrackedAdapter()
        pool = adapter.poolmanager.connection_from_url("https://example.invalid")
        self.assertIs(pool.ConnectionCls, ai_handler._TrackedHTTPSConnection)

        conn = ai_handler._TrackedHTTPSConnection("example.invalid")
        with mock.patch.object(ai_handler.HTTPSConnection, "connect"):
            conn.connect()
        self.assertIn(conn, ai_handler._HOSTED_CONNECTIONS)

    def test_an_abort_closes_hosted_connections(self):
        closed = []

        class Conn:
            sock = type("S", (), {"shutdown": staticmethod(lambda how: closed.append(how))})()

            def close(self):
                closed.append("close")

        conn = Conn()
        ai_handler._HOSTED_CONNECTIONS.add(conn)
        ai_handler.abort_active_requests()
        self.assertIn("close", closed)
        self.assertEqual(len(ai_handler._HOSTED_CONNECTIONS), 0)


if __name__ == "__main__":
    unittest.main()
