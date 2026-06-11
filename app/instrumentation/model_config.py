import os

_TIER = os.getenv("MODEL_TIER", "flash")

# Model ids come from env so you can switch families (e.g. to Gemini 3) without
# code changes. Defaults stay on 2.5 so nothing breaks until you set the env var:
#   export GEMINI_FLASH_MODEL=<gemini-3 flash id>
#   export GEMINI_PRO_MODEL=<gemini-3 pro id>
FLASH = os.getenv("GEMINI_FLASH_MODEL", "gemini-2.5-flash")
PRO = os.getenv("GEMINI_PRO_MODEL", "gemini-2.5-pro")


def model(prod_model: str = "") -> str:
    """Return the model for the current tier. Ids come from FLASH/PRO (env-driven).

    flash tier → FLASH ; pro tier → PRO.
    The passed arg is legacy and ignored — switch models via the env vars above.
    """
    return FLASH if _TIER == "flash" else PRO
