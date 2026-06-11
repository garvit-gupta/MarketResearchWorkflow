import os
import time
import random
from google import genai
from google.genai.errors import ClientError

_client = None


def generate_with_retry(client: genai.Client, model: str, contents, config, max_retries: int = 4, base_delay: float = 15.0):
    """Call generate_content with backoff on 429, and retry when the model returns
    empty text (Gemini 3 can return no text on a truncated response — which would
    otherwise crash callers doing json.loads(response.text))."""
    for attempt in range(max_retries):
        try:
            resp = client.models.generate_content(model=model, contents=contents, config=config)
        except ClientError as e:
            if e.code == 429 and attempt < max_retries - 1:
                delay = base_delay * (2 ** attempt) + random.uniform(0, 3)
                print(f"  [Gemini] 429 rate limit — retrying in {delay:.1f}s (attempt {attempt + 1}/{max_retries})")
                time.sleep(delay)
                continue
            raise
        if getattr(resp, "text", None):
            return resp
        if attempt < max_retries - 1:
            print(f"  [Gemini] empty response text — retrying ({attempt + 1}/{max_retries})")
            time.sleep(3)
    raise RuntimeError(f"Gemini returned empty text after {max_retries} attempts (model={model})")


def get_gemini_client() -> genai.Client:
    """
    Initialize or return the cached official Google GenAI Client.
    Loads GOOGLE_API_KEY from environment, or falls back to Vertex AI environment variables.
    """
    global _client
    if _client is not None:
        return _client

    api_key = os.getenv("GOOGLE_API_KEY")
    if not api_key:
        project = os.getenv("GOOGLE_CLOUD_PROJECT")
        location = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
        if project:
            _client = genai.Client(vertexai=True, project=project, location=location)
            return _client
        raise ValueError("Missing GOOGLE_API_KEY or GOOGLE_CLOUD_PROJECT in environment variables.")

    _client = genai.Client(api_key=api_key)
    return _client
