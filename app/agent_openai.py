"""The same agent as agent.ClaudeAgent, for people who pick OpenAI on the first screen.

Uses the Responses API with a structured-output schema (the AgentOutput model), so both providers return
the same shape and the rest of the app doesn't care which one ran.
"""
from __future__ import annotations

from .agent import SYSTEM_PROMPT, AgentError, AgentMessage, AgentOutput, _clean, build_user_prompt


class OpenAIAgent:
    name = "openai"

    def __init__(self, model: str, client=None, api_key: str | None = None):
        self.model = model
        if client is None:
            import openai
            client = openai.OpenAI(api_key=api_key) if api_key else openai.OpenAI()
        self.client = client

    @property
    def source_label(self) -> str:
        return self.model

    def run(self, person_name: str, messages: list[AgentMessage], answered: list[tuple[str, str]]) -> AgentOutput:
        import openai
        try:
            resp = self.client.responses.parse(
                model=self.model,
                instructions=SYSTEM_PROMPT,
                input=build_user_prompt(person_name, messages, answered),
                text_format=AgentOutput,
                max_output_tokens=16000,
                store=False,
            )
        except openai.RateLimitError as e:
            raise AgentError("OpenAI rate limit reached, try again shortly") from e
        except openai.AuthenticationError as e:
            raise AgentError("OpenAI rejected the API key. Check it in Settings") from e
        except openai.APIStatusError as e:
            raise AgentError(f"OpenAI API error {e.status_code}") from e
        except openai.APIConnectionError as e:
            raise AgentError("Could not reach the OpenAI API") from e
        if getattr(resp, "status", "completed") == "incomplete":
            raise AgentError("OpenAI's answer was cut off")
        parsed = resp.output_parsed
        if parsed is None:
            raise AgentError("OpenAI declined to summarise this conversation or didn't match the schema")
        return _clean(parsed, messages)


def check_openai_key(model: str, api_key: str) -> None:
    """Free call: look the model up with this key. Raises ProviderError with a message for the person."""
    import openai
    from .provider import ProviderError
    try:
        openai.OpenAI(api_key=api_key, max_retries=1, timeout=20).models.retrieve(model)
    except openai.AuthenticationError as e:
        raise ProviderError("OpenAI didn't accept this API key") from e
    except openai.PermissionDeniedError as e:
        raise ProviderError("This key can't use that model") from e
    except openai.NotFoundError as e:
        raise ProviderError(f"OpenAI has no model called {model}, or this key can't see it") from e
    except openai.APIStatusError as e:
        raise ProviderError(f"OpenAI answered with error {e.status_code}, try again") from e
    except openai.APIConnectionError as e:
        raise ProviderError("Couldn't reach OpenAI. Check your internet connection") from e
