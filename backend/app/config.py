from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    postgres_user: str
    postgres_password: str
    postgres_db: str
    postgres_test_db: str
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    prometheus_url: str = "http://127.0.0.1:9090"
    gemini_api_key: str = ""
    github_token: SecretStr = SecretStr("")
    llm_model: str = "gemini-3.8-flash"
    shop_repo_path: str = r"C:\zea-shop"
    shop_allowed_dirs: str = "src/checkout,src/payment"
    sandbox_checkout_container: str = "checkout"
    sandbox_frontend_container: str = "frontend"
    sandbox_checkout_dockerfile: str = "src/checkout/Dockerfile"
    jaeger_url: str = "http://127.0.0.1:8080/jaeger/ui"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()