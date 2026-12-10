# pyright: strict
"""The real model the tests run on.

The founder's choice for testing is GLM 5.3 Flash on NVIDIA NIM. On 2026-11-12 NIM accepted
the key and listed `z-ai/glm-5.3-flash`, but did not answer generation requests, so the tests
run the same model on Mistral. Both go through the SDK's own `LiteLLMModel`.

To move back to NIM: set `MODEL_ID = "nvidia_nim/z-ai/glm-5.3-flash"` and
`API_KEY_ENV = "NVIDIA_NIM_API_KEY"`.
"""

import os

from strands.models.litellm import LiteLLMModel

MODEL_ID = "mistral/zai-glm-5-3-flash"
API_KEY_ENV = "MISTRAL_API_KEY"


def model_under_test() -> LiteLLMModel:
    """A fresh model instance. Each agent gets its own."""
    return LiteLLMModel(client_args={"api_key": os.environ[API_KEY_ENV]}, model_id=MODEL_ID)
