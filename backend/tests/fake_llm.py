"""A fake model that plays back a script. Each step is a reply text or a list of tool calls."""

import json

from app.agent.llm import Reply


def call(name, **arguments):
    return {"name": name, "arguments": json.dumps(arguments)}


class FakeLLM:
    model = "fake"

    def __init__(self, *steps):
        self.steps = list(steps)
        self.seen = []  # the messages sent on each request
        self.tools = []

    async def complete(self, messages, tools, on_text=None):
        self.seen.append(messages)
        self.tools = tools
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            if on_text:
                for word in step.split(" "):
                    on_text(word + " ")
            return Reply({"role": "assistant", "content": step}, 10, 5)
        calls = [
            {"id": f"c{len(self.seen)}-{i}", "type": "function", "function": f}
            for i, f in enumerate(step)
        ]
        return Reply({"role": "assistant", "content": "", "tool_calls": calls}, 10, 5)

    async def aclose(self):
        pass
