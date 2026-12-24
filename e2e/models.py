"""The model packages the pairings generate Blood from, all of them the Rust repository's own."""
SERVICE = "e2e/weather-service"
FIXTURES = f"{SERVICE}/tests/fixtures"
CLIENT = "e2e/weather-client/tests/fixtures"
MODELS = "tests/models"

# Blood package: (side, model package, generator options). Two models may name one namespace, so
# each package is generated under its own.
PACKAGES = {
    "weather": ("server", f"{MODELS}/weather", ["mcp", "explorer"]),
    "weather_sdk": ("client", f"{MODELS}/weather", []),
    "shop": ("server", f"{SERVICE}/versioned", ["mcp"]),
    "runner_service": ("server", f"{MODELS}/runner-channel", []),
    "runner_service_sdk": ("client", f"{MODELS}/runner-channel", []),
    "shop_sdk": ("client", f"{SERVICE}/versioned", []),
}
