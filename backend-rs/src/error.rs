use axum::{
    http::StatusCode,
    response::{IntoResponse, Response},
    Json,
};
use serde_json::json;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum ApiError {
    #[error("{0}")]
    Validation(String),
    #[error("{0}")]
    NotFound(String),
    #[error("Unauthorized")]
    Unauthorized,
    #[error("Request line is too long")]
    UriTooLong,
    #[error("Internal server error")]
    Internal(#[source] Option<Box<dyn std::error::Error + Send + Sync>>),
}

impl ApiError {
    pub fn internal_msg(msg: impl Into<String>) -> Self {
        let m = msg.into();
        let err: Box<dyn std::error::Error + Send + Sync> = m.into();
        Self::Internal(Some(err))
    }

    pub fn status_and_code(&self) -> (StatusCode, &'static str, String) {
        match self {
            ApiError::Validation(msg) => (StatusCode::BAD_REQUEST, "validation_error", msg.clone()),
            ApiError::NotFound(msg) => (StatusCode::NOT_FOUND, "not_found", msg.clone()),
            ApiError::Unauthorized => (
                StatusCode::UNAUTHORIZED,
                "unauthorized",
                "Unauthorized".to_string(),
            ),
            ApiError::UriTooLong => (
                StatusCode::URI_TOO_LONG,
                "validation_error",
                "Request line is too long".to_string(),
            ),
            ApiError::Internal(_) => (
                StatusCode::INTERNAL_SERVER_ERROR,
                "internal_error",
                "Internal server error".to_string(),
            ),
        }
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        let (status, code, message) = self.status_and_code();
        (status, Json(json!({ "code": code, "message": message }))).into_response()
    }
}

impl From<rusqlite::Error> for ApiError {
    fn from(err: rusqlite::Error) -> Self {
        ApiError::Internal(Some(Box::new(err)))
    }
}

impl From<std::io::Error> for ApiError {
    fn from(err: std::io::Error) -> Self {
        ApiError::Internal(Some(Box::new(err)))
    }
}

impl From<serde_json::Error> for ApiError {
    fn from(err: serde_json::Error) -> Self {
        ApiError::Internal(Some(Box::new(err)))
    }
}

pub type ApiResult<T> = Result<T, ApiError>;
