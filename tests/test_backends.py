import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from hwassist import backends as B
from hwassist.agent import Agent, BackendError
from hwassist.fixture_runner import FixtureRunner


# ------------------------------------------------------------- rules backend
@pytest.mark.parametrize("question,expected", [
    ("How much RAM do I have?", ["get_memory_info"]),
    ("Can I add more RAM, and how much?", ["get_memory_upgrade_info"]),
    ("what is the maximum memory my laptop supports", ["get_memory_upgrade_info"]),
    ("how many free ram slots", ["get_memory_upgrade_info"]),
    ("Is my SSD NVMe?", ["get_storage_info"]),
    ("and what about the GPU?", ["get_gpu_info"]),
    ("which processor and how many cores", ["get_cpu_info"]),
    ("battery health", ["get_battery_info"]),
    ("what's my laptop model and bios version", ["get_system_overview"]),
    ("which linux distro am I on", ["get_system_overview"]),
    ("why can't you see more info", ["get_capabilities"]),
])
def test_routing(question, expected):
    assert B.route(question) == expected


def test_routing_everything_help_and_unknown():
    assert len(B.route("tell me everything about my laptop")) == 6
    assert B.route("hello") is None and B.route("what can you do?") is None
    assert B.route("what is the capital of France") == []


def test_rules_answers_assignment_examples():
    agent = Agent(B.RulesBackend(), FixtureRunner("laptop"))
    a = agent.ask("Can I add more RAM, and how much?")
    assert "16 GB in 1 of 2 slots" in a and "64 GB" in a and "up to 32 GB" in a
    assert "Yes" in agent.ask("Is my SSD NVMe?")
    follow = agent.ask("and what about the GPU?")  # follow-up
    assert "NVIDIA" in follow and "Iris Xe" in follow


def test_rules_says_i_dont_know_instead_of_guessing(locked):
    agent = Agent(B.RulesBackend(), locked)
    a = agent.ask("Can I add more RAM, and how much?")
    assert a.startswith("I can't determine that")
    assert "64 GB" not in a and "slot count" in a and "print-sudoers" in a
    assert "I can't determine" in agent.ask("what gpu do I have")
    assert "I didn't find a battery" in agent.ask("battery")


def test_rules_off_topic_gets_help_not_a_guess():
    runner = FixtureRunner("laptop")
    out = Agent(B.RulesBackend(), runner).ask("what is the capital of France")
    assert "hardware" in out and runner.calls == []


# ------------------------------------------------ fake Ollama server (per docs)
class FakeOllama:
    def __init__(self, replies, tags=None, status=200, error="model not found"):
        self.replies, self.requests, self.status, self.error = list(replies), [], status, error
        self.tags = tags if tags is not None else ["llama3.2:latest"]
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/api/tags":
                    self._send(200, {"models": [{"name": n} for n in outer.tags]})
                else:
                    self._send(404, {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                if outer.status != 200:
                    return self._send(outer.status, {"error": outer.error})
                self._send(200, outer.replies.pop(0))

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def ollama():
    made = []

    def make(*a, **kw):
        s = FakeOllama(*a, **kw)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def tool_reply(name, args):
    return {"message": {"role": "assistant", "content": "", "tool_calls": [{"type": "function", "function": {"index": 0, "name": name, "arguments": args}}]}}


def text_reply(text):
    return {"message": {"role": "assistant", "content": text}}


def test_full_ollama_loop_matches_documented_format(ollama):
    srv = ollama([tool_reply("get_memory_upgrade_info", {}), text_reply("You can add one stick of up to 32 GB.")])
    agent = Agent(B.OllamaBackend("llama3.2", srv.url), FixtureRunner("laptop"))
    assert agent.ask("Can I add more RAM?") == "You can add one stick of up to 32 GB."
    first, second = srv.requests
    assert first["stream"] is False and first["model"] == "llama3.2"
    assert first["tools"][0]["type"] == "function" and first["messages"][0]["role"] == "system"
    # second request carries the assistant tool_calls + a role=tool message with tool_name
    roles = [m["role"] for m in second["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]
    assert second["messages"][3]["tool_name"] == "get_memory_upgrade_info"
    assert json.loads(second["messages"][3]["content"])["data"]["largest_module_gb"] == 32


def test_ollama_arguments_as_json_string_and_garbage(ollama):
    srv = ollama([tool_reply("get_memory_upgrade_info", '{"include_empty_slots": true}'), text_reply("done")])
    agent = Agent(B.OllamaBackend("llama3.2", srv.url), FixtureRunner("laptop"))
    agent.ask("slots?")
    assert json.loads(agent.history[2]["content"])["data"]["empty_slots"] == ["DIMM B"]

    turn = B.parse_ollama_message({"message": {"tool_calls": [{"function": {"name": "x", "arguments": "not json"}}]}})
    assert turn.tool_calls[0].arguments == {"_unparsed": "not json"}
    with pytest.raises(BackendError):
        B.parse_ollama_message({"nope": 1})


def test_small_model_hallucinating_a_tool_is_contained(ollama):
    srv = ollama([tool_reply("bash", {"command": "cat /etc/shadow"}), text_reply("I can't do that.")])
    runner = FixtureRunner("laptop")
    agent = Agent(B.OllamaBackend("llama3.2", srv.url), runner)
    agent.ask("show me the shadow file")
    assert runner.calls == []


def test_ollama_errors_are_friendly(ollama):
    srv = ollama([], status=404)
    with pytest.raises(BackendError, match="ollama pull"):
        B.OllamaBackend("nomodel", srv.url).chat([{"role": "user", "content": "hi"}], [])
    with pytest.raises(BackendError, match="Could not reach Ollama"):
        B.OllamaBackend("x", "http://127.0.0.1:1").chat([{"role": "user", "content": "hi"}], [])


def test_ollama_ready_and_pick_backend(ollama):
    srv = ollama([], tags=["llama3.2:latest", "qwen2.5:7b"])
    assert B.ollama_ready(srv.url, "llama3.2") == (True, "llama3.2:latest", "Ollama is ready.")
    assert B.ollama_ready(srv.url, "qwen2.5:7b")[0] is True
    ok, _, msg = B.ollama_ready(srv.url, "mistral")
    assert not ok and "ollama pull mistral" in msg
    backend, note = B.pick_backend("auto", "llama3.2", srv.url)
    assert isinstance(backend, B.OllamaBackend) and "nothing leaves" in note
    backend, note = B.pick_backend("auto", "mistral", srv.url)
    assert isinstance(backend, B.RulesBackend) and "rules" in note
    backend, note = B.pick_backend("auto", "llama3.2", "http://127.0.0.1:1")
    assert isinstance(backend, B.RulesBackend) and "not running" in note
    assert isinstance(B.pick_backend("rules")[0], B.RulesBackend)
    with pytest.raises(BackendError):
        B.pick_backend("ollama", "llama3.2", "http://127.0.0.1:1")


def test_cpu_answer_grammar_for_single_core():
    from hwassist.backends import fmt_cpu
    s = fmt_cpu({"model_name": "X", "physical_cores": 1, "logical_cpus": 1, "max_ghz": None, "is_virtual_machine": False}, [])
    assert "1 physical core and 1 thread" in s and "cores" not in s and "threads" not in s


def test_model_without_tool_support_gets_a_clear_message(ollama):
    srv = ollama([], status=400, error="phi3:mini does not support tools")
    with pytest.raises(BackendError, match="ollama pull llama3.2"):
        B.OllamaBackend("phi3:mini", srv.url).chat([{"role": "user", "content": "hi"}], [])
