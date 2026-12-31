from wykoj.config import load_config

DB_URI = load_config()["DB_URI"]

TORTOISE_CONFIG = {
    "connections": {
        "default": DB_URI
    },
    "apps": {
        "models": {
            "models": ["wykoj.models", "aerich.models"],
            "default_connection": "default"
        }
    }
}
