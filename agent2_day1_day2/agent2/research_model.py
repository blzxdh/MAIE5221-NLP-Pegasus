"""Small model boundary for the two-step research workflow."""

import asyncio
import copy
import math
import os
from typing import Protocol


class ResearchModel(Protocol):
    def complete(self, system_prompt: str, user_prompt: str) -> str:
        """Return one text response without executing tools."""


class ModelError(Exception):
    """An error whose code and message are safe to return to the planner."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class CamelResearchModel:
    """Use the project's DeepSeek/HKGAI factory, with no tool access.

    An explicitly supplied backend is useful for CAMEL's offline StubModel
    and must otherwise obey the project's provider policy. Each completion
    uses a new ChatAgent, so one task cannot read another task's chat history.
    The async model request is cancelled when the completion timeout expires.
    Each live completion owns a fresh provider backend and closes its clients
    before its event loop ends. For an injected standard live backend, copy the
    provider configuration, never its pooled SDK clients. The original backend
    remains caller-owned. StubModel can be borrowed unchanged for offline tests.
    """

    name = "camel"

    def __init__(self, backend=None, *, timeout=30):
        self.backend = backend
        self.timeout = timeout
        model_type = getattr(backend, "model_type", "")
        self.is_mock = str(getattr(model_type, "value", model_type)).lower() == "stub"

    def _backend(self):
        if self.backend is not None:
            # An injected live backend must obey the same course policy as the
            # default factory. Explicit STUB backends remain available offline.
            if self.is_mock:
                return self.backend
            try:
                from camel.models import DeepSeekModel, OpenAICompatibleModel
                allowed = type(self.backend) is DeepSeekModel
                if type(self.backend) is OpenAICompatibleModel:
                    allowed = bool(os.getenv('HKGAI_BASE_URL') and os.getenv('HKGAI_MODEL'))
                    allowed = allowed and getattr(self.backend, '_url', None) == os.getenv('HKGAI_BASE_URL')
                    allowed = allowed and str(self.backend.model_type) == os.getenv('HKGAI_MODEL')
            except ImportError:
                raise ModelError('MODEL_CONFIG_ERROR', 'Install CAMEL to use the research model.') from None
            if not allowed:
                raise ModelError('MODEL_CONFIG_ERROR', 'The supplied research backend must use DeepSeek or configured HKGAI.')
            try:
                # A caller may share this backend with Workforce on a different
                # loop. Reusing its async client fails on the next query/retry.
                # Copy only the supported provider constructor configuration;
                # custom subclass behaviour and SDK transports are not copied.
                return type(self.backend)(
                    model_type=self.backend.model_type,
                    model_config_dict=copy.deepcopy(self.backend.model_config_dict),
                    api_key=self.backend._api_key, url=self.backend._url,
                    token_counter=self.backend._token_counter,
                    timeout=self.timeout, max_retries=0,
                )
            except Exception:
                raise ModelError('MODEL_CONFIG_ERROR', 'The supplied research backend could not be copied safely.') from None
        provider = os.getenv("MAS_LLM_PROVIDER", "deepseek").lower()
        if provider not in {"deepseek", "hkgai"}:
            raise ModelError("MODEL_CONFIG_ERROR", "Research requires DeepSeek or HKGAI.")
        required = ("DEEPSEEK_API_KEY",) if provider == "deepseek" else (
            "HKGAI_API_KEY", "HKGAI_MODEL", "HKGAI_BASE_URL")
        if not all(os.getenv(key, "").strip() for key in required):
            raise ModelError("MODEL_CONFIG_ERROR", f"Configure the {provider} credentials before research.")
        try:
            from mas.llm import create_model
            return create_model(provider=provider, temperature=0.2,
                                timeout=self.timeout, max_retries=0)
        except ImportError:
            raise ModelError("MODEL_CONFIG_ERROR", "Install the project to enable its CAMEL model adapter.") from None
        except Exception:
            raise ModelError("MODEL_CONFIG_ERROR", "The research model could not be configured.") from None

    @staticmethod
    async def _close_owned_backend(backend):
        """Close CAMEL's SDK clients on the loop that performed the request."""
        failed = False
        try:
            client = getattr(backend, '_async_client', None)
            close = getattr(client, 'close', None)
            if callable(close):
                await asyncio.wait_for(close(), timeout=5)
        except Exception:
            failed = True
        finally:
            try:
                client = getattr(backend, '_client', None)
                close = getattr(client, 'close', None)
                if callable(close):
                    close()
            except Exception:
                failed = True
        if failed:
            raise ModelError('MODEL_CLEANUP_ERROR', 'The research model connection could not be closed.')

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        if (type(self.timeout) not in (int, float) or not math.isfinite(self.timeout)
                or not 0 < self.timeout <= 60):
            raise ModelError("MODEL_CONFIG_ERROR", "Model timeout must be in (0, 60].")
        if (not isinstance(system_prompt, str) or len(system_prompt) > 5000
                or not isinstance(user_prompt, str) or len(user_prompt) > 40000):
            raise ModelError("MODEL_INPUT_ERROR", "The model input exceeds its text budget.")
        try:
            from camel.agents import ChatAgent

            async def request():
                owned = self.backend is None or not self.is_mock
                backend = self._backend()
                failed = True
                try:
                    agent = ChatAgent(system_message=system_prompt, model=backend,
                                      tools=[], external_tools=[], message_window_size=4,
                                      max_iteration=1, retry_attempts=1, step_timeout=self.timeout)
                    response = await asyncio.wait_for(agent.astep(user_prompt), timeout=self.timeout)
                    failed = False
                    return response
                finally:
                    if owned:
                        try:
                            await self._close_owned_backend(backend)
                        except Exception:
                            # Preserve the request's timeout/error if cleanup also
                            # fails. A cleanup failure after success stays visible.
                            if not failed:
                                raise

            response = asyncio.run(request())
            messages = response.msgs if response is not None else []
            text = messages[0].content if len(messages) == 1 else None
            if not isinstance(text, str) or not text.strip() or len(text) > 16000:
                raise ModelError("MODEL_RESPONSE_ERROR", "The model returned empty or oversized text.")
            return text
        except ModelError:
            raise
        except TimeoutError:
            raise ModelError("MODEL_TIMEOUT", "The research model timed out.") from None
        except ImportError:
            raise ModelError("MODEL_CONFIG_ERROR", "Install CAMEL to use the research model.") from None
        except Exception as exc:
            # SDK timeouts inherit APIConnectionError, not Python TimeoutError.
            # Keep authentication, HTTP and unexpected errors non-retryable.
            try:
                from openai import APIConnectionError, APITimeoutError
            except ImportError:
                pass
            else:
                if isinstance(exc, APITimeoutError):
                    raise ModelError("MODEL_TIMEOUT", "The research model timed out.") from None
                if isinstance(exc, APIConnectionError):
                    raise ModelError("MODEL_CONNECTION_ERROR", "The research model connection failed.") from None
            raise ModelError("MODEL_ERROR", "The research model call failed.") from None
