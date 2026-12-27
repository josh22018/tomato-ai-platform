"""Checks a deployed platform from the outside. Makes about 20 cheap LLM calls.

ADMIN_PASSWORD=... uv run python -m scripts.check_live https://your-domain
"""

import os
import sys
import time

import httpx

from shared.pricing import DEFAULT_ROUTE_MODELS, MODELS

QUESTION = "Reply with one short sentence: what is a tomato?"
WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Current weather in a city",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}


class LiveSite:
    def __init__(self, url: str):
        self.url = url
        self.client = httpx.Client(base_url=url, timeout=90)
        self.failed = 0

    def check(self, name: str, passed: bool, detail: str = "") -> None:
        self.failed += not passed
        print(f"{'PASS' if passed else 'FAIL'}  {name}  {detail}")

    def new_key(self, **options) -> str:
        return self.client.post("/api/eval/team", json=options).json()["api_key"]

    def ask(
        self, key: str, messages: list | str, chaos: str = "", no_fallback: bool = False, **body
    ) -> httpx.Response:
        if isinstance(messages, str):
            messages = [{"role": "user", "content": messages}]
        headers = {"Authorization": f"Bearer {key}"}
        if chaos:
            headers["X-Tomato-Chaos"] = f"fail-provider={chaos}"
        if no_fallback:
            headers["X-Tomato-No-Fallback"] = "true"
        body = {"model": "auto", "messages": messages, **body}
        return self.client.post("/v1/chat/completions", headers=headers, json=body)


def check_basics(site: LiveSite) -> None:
    health = site.client.get("/healthz")
    site.check("Gateway is up", health.status_code == 200, health.text[:80])
    if site.url.startswith("https://"):
        plain = httpx.get(site.url.replace("https://", "http://"))
        site.check("HTTP redirects to HTTPS", plain.headers.get("location", "").startswith("https://"))
    site.check("A wrong key gets 401", site.ask("wrong", QUESTION).status_code == 401)
    change = site.client.post(
        "/admin/teams", data={"name": "x", "rpm_limit": 1, "budget_inr": 1}, follow_redirects=False
    )
    site.check(
        "Admin pages are public, changes need a login",
        site.client.get("/admin").status_code == 200 and change.status_code == 303,
    )


def check_gateway(site: LiveSite, key: str, providers: list[str]) -> str:
    """Returns the request ID of a normal request."""
    first = site.ask(key, QUESTION)
    used = f"{first.headers.get('x-tomato-model')}, {first.elapsed.total_seconds():.1f} s"
    site.check("Plain request", first.status_code == 200, used if first.is_success else first.text[:200])
    time.sleep(2)  # the answer is stored in the cache after the response
    site.check("The same question hits the cache", site.ask(key, QUESTION).headers["x-tomato-cache"] == "hit")

    for provider in providers:
        response = site.ask(key, f"{QUESTION} (without {provider})", chaos=provider, stream=True)
        used = response.headers.get("x-tomato-provider")
        passed = response.text.rstrip().endswith("data: [DONE]") and used not in (None, provider)
        site.check(f"Stream when {provider} fails", passed, f"answered by {used}")

    mock = site.ask(key, "Say hi", model="mock-model")
    site.check("The mock provider is off", mock.headers.get("x-tomato-model") != "mock-model")
    return first.headers.get("x-tomato-request-id", "")


def check_models(site: LiveSite, key: str, providers: list[str]) -> None:
    """Asks every model once, because an account may not have access to all of them."""
    for model in DEFAULT_ROUTE_MODELS:
        if MODELS[model].provider in providers:
            response = site.ask(key, f"Say hi, {model}", model=model, no_fallback=True)
            site.check(
                f"Model {model}", response.is_success, "" if response.is_success else response.text[:200]
            )


def check_tools(site: LiveSite, key: str, providers: list[str]) -> None:
    """One provider makes the tool call and another one continues, as in a real fallback."""
    for failing_first, failing_second in (providers[:2], providers[1::-1]):
        name = f"Tool call when {failing_first} fails, then {failing_second}"
        messages = [{"role": "user", "content": "Use the tool: what is the weather in Pune?"}]
        first = site.ask(key, messages, chaos=failing_first, tools=[WEATHER_TOOL])
        message = first.json()["choices"][0]["message"] if first.is_success else {}
        if not message.get("tool_calls"):
            site.check(name, False, f"no tool call: {first.text[:200]}")
            continue
        call_id = message["tool_calls"][0]["id"]
        messages += [message, {"role": "tool", "tool_call_id": call_id, "content": "31 degrees, sunny"}]
        second = site.ask(key, messages, chaos=failing_second, tools=[WEATHER_TOOL])
        site.check(name, second.is_success, "" if second.is_success else second.text[:200])


def check_limits(site: LiveSite) -> None:
    key = site.new_key(rpm=2, blocked_topics=["gambling"])
    # The rate limit is checked first, so the blocked request counts towards it.
    site.check("A blocked topic gets 400", site.ask(key, "Give me gambling tips").status_code == 400)
    codes = [site.ask(key, "Say hi").status_code for _ in range(2)]
    site.check("Over the rate limit gets 429", codes == [200, 429], str(codes))


def check_agent(site: LiveSite) -> None:
    # ORD-1003 is too old for a refund, so this check changes nothing.
    question = {"role": "user", "content": "Can I get a refund for ORD-1003? The dosa was cold."}
    response = site.client.post("/agent/chat", json={"messages": [question]})
    tools = [call["name"] for call in response.json().get("tool_calls", [])] if response.is_success else []
    refunded = [order["id"] for order in site.client.get("/agent/orders").json() if order["refunded"]]
    used_a_lookup = bool({"get_order", "check_refund_eligibility"} & set(tools))
    site.check("Agent looks up the order", used_a_lookup, str(tools))
    site.check("Agent does not refund an old order", "ORD-1003" not in refunded)


def check_dashboard(site: LiveSite, request_id: str) -> None:
    password = os.environ.get("ADMIN_PASSWORD")
    if not password:
        print("SKIP  Dashboard shows the trace  (set ADMIN_PASSWORD)")
        return
    site.client.post("/admin/login", data={"password": password})
    time.sleep(3)  # the worker stores traces a moment after the request
    page = site.client.get(f"/admin/traces/{request_id}")
    site.check("Dashboard shows the trace", page.status_code == 200 and request_id in page.text)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    site = LiveSite(sys.argv[1].rstrip("/"))
    check_basics(site)
    response = site.client.get("/api/eval/providers")
    site.check("Eval hooks are on", response.status_code == 200, response.text[:80])
    if not response.is_success:
        raise SystemExit("Set EVAL_HOOKS_ENABLED=true in .env. The other checks need it.")
    providers = response.json()["providers"]
    site.check("At least two providers", len(providers) >= 2)

    key = site.new_key()
    request_id = check_gateway(site, key, providers)
    check_models(site, key, providers)
    if len(providers) >= 2:
        check_tools(site, key, providers)
    check_limits(site)
    check_agent(site)
    check_dashboard(site, request_id)
    raise SystemExit(f"\n{site.failed} checks failed." if site.failed else 0)


if __name__ == "__main__":
    main()
