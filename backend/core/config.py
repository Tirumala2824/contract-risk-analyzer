from pydantic_settings import BaseSettings
from pydantic import Field, model_validator
from functools import lru_cache
from typing import List, Union
from urllib.parse import quote_plus

class Settings(BaseSettings):
    """Application configuration settings."""
    
    # Application
    app_name: str = Field(default="Contract Risk Analyzer")
    app_version: str = Field(default="1.0.0")
    app_env: str = Field(default="local")
    debug: Union[bool, str] = Field(default=True)

    # Authentication (JWT Bearer)
    jwt_verification_key: str = Field(default="")
    jwt_algorithms: str = Field(default="HS256")
    jwt_issuer: str = Field(default="")
    jwt_audience: str = Field(default="")

    # CORS
    cors_allowed_origins: str = Field(default="http://localhost:8000,http://127.0.0.1:8000")
    
    # MongoDB
    mongodb_url: str = Field(default="mongodb://localhost:27017")
    mongodb_database: str = Field(default="contract_risk_analyzer")
    mongodb_username: str = Field(default="")
    mongodb_password: str = Field(default="")
    mongodb_host: str = Field(default="")
    mongodb_use_srv: bool = Field(default=False)
    
    # Azure OpenAI
    azure_openai_api_key: str = Field(default="")
    azure_openai_endpoint: str = Field(default="", alias="AZURE_OPENAI_URL")
    azure_openai_api_version: str = Field(default="2024-05-01-preview")
    azure_openai_model: str = Field(default="gpt-4o", alias="AZURE_OPENAI_MODEL") 
    azure_embedding_model: str = Field(default="text-embedding-3-small", alias="AZURE_EMBEDDING_MODEL")

    # OpenAI (Legacy/Fallback)
    openai_api_key: str = Field(default="")
    
    # Upload settings
    max_file_size_mb: int = Field(default=50)
    allowed_extensions: str = Field(default="pdf,docx,xlsx")
    upload_dir: str = Field(default="uploads")
    
    @property
    def allowed_extensions_list(self) -> List[str]:
        """Get allowed extensions as a list."""
        return [ext.strip().lower() for ext in self.allowed_extensions.split(",")]
    
    @property
    def max_file_size_bytes(self) -> int:
        """Get max file size in bytes."""
        return self.max_file_size_mb * 1024 * 1024

    @property
    def is_local_environment(self) -> bool:
        """Return True when running in a local/development environment."""
        return self.app_env.strip().lower() in {"local", "dev", "development", "test"}

    @property
    def jwt_algorithms_list(self) -> List[str]:
        """Get configured JWT signing algorithms as a list."""
        return [alg.strip() for alg in self.jwt_algorithms.split(",") if alg.strip()]

    @property
    def cors_allowed_origins_list(self) -> List[str]:
        """Get configured trusted CORS origins as a list."""
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]

    @property
    def has_complete_auth_config(self) -> bool:
        """Return True when all required JWT verification settings are configured."""
        return bool(
            self.jwt_verification_key.strip()
            and self.jwt_issuer.strip()
            and self.jwt_audience.strip()
            and self.jwt_algorithms_list
        )

    def validate_auth_config(self) -> None:
        """Validate authentication and CORS security configuration."""
        algorithms = self.jwt_algorithms_list
        if not algorithms or any(alg.lower() == "none" for alg in algorithms):
            raise ValueError("JWT_ALGORITHMS must contain at least one signed algorithm and must not include 'none'.")

        if "*" in self.cors_allowed_origins_list:
            raise ValueError("CORS_ALLOWED_ORIGINS must not contain wildcard '*' when credentials are enabled.")

        if not self.is_local_environment and not self.has_complete_auth_config:
            raise RuntimeError(
                "Missing required JWT authentication configuration "
                "(JWT_VERIFICATION_KEY, JWT_ISSUER, JWT_AUDIENCE) in non-local environment."
            )

    @model_validator(mode='after')
    def assemble_db_connection(self) -> 'Settings':
        """Assemble database connection string and validate security settings."""
        if self.mongodb_host and self.mongodb_username and self.mongodb_password:
            protocol = "mongodb+srv" if self.mongodb_use_srv else "mongodb"
            username = quote_plus(self.mongodb_username)
            password = quote_plus(self.mongodb_password)
            self.mongodb_url = f"{protocol}://{username}:{password}@{self.mongodb_host}"
        self.validate_auth_config()
        return self

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False

# Risk domain weights for overall score calculation
RISK_DOMAIN_WEIGHTS = {
    "legal": 0.25,
    "compliance": 0.20,
    "financial": 0.20,
    "operational": 0.10,
    "security": 0.15,
    "fraud": 0.10
}

# Risk level thresholds
# Risk level thresholds
RISK_LEVELS = {
    "low": (0, 20),
    "medium": (21, 40),
    "high": (41, 60),
    "very_high": (61, 80),
    "critical": (81, 100)
}

@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
