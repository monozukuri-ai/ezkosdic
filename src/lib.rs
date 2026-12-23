//! Read KOSDIC drawings without extracting files to disk.
//!
//! [inspect] validates a container and its header. [parse] also checks the
//! STEP data section and reference graph. Source ranges always address the
//! expanded, unmodified Part 21 bytes in [Document::stp].
mod container;
mod decoder;
mod document;
pub mod drawing;
mod preview;
#[cfg(feature = "python")]
mod python;
mod reader;

pub use document::{Document, Entity, Field, Info, Record, Value};
pub use reader::{inspect, parse};
use serde::Serialize;

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("invalid KOS cabinet: {0}")]
    Cabinet(String),
    #[error("invalid KOSDIC header: {0}")]
    Header(String),
    #[error("{0}")]
    Syntax(#[from] stepq::Error),
    #[error("invalid STEP data: {0}")]
    Data(String),
    #[error("limit exceeded: {0}")]
    Limit(&'static str),
}

pub type Result<T> = std::result::Result<T, Error>;

#[derive(Clone, Copy, Debug, Default)]
pub enum Encoding {
    #[default]
    Auto,
    Utf8,
    Cp949,
}

#[derive(Clone, Copy, Debug)]
pub struct Options {
    pub strict: bool,
    pub preview: bool,
    pub encoding: Encoding,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            strict: true,
            preview: true,
            encoding: Encoding::Auto,
        }
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct Diagnostic {
    pub code: &'static str,
    pub message: String,
    pub entity_id: Option<u64>,
    pub offset: Option<usize>,
}

impl Diagnostic {
    pub(crate) fn new(
        code: &'static str,
        message: impl Into<String>,
        entity_id: Option<u64>,
    ) -> Self {
        Self {
            code,
            message: message.into(),
            entity_id,
            offset: None,
        }
    }
}

pub const MAX_FILE_BYTES: usize = 128 * 1024 * 1024;
pub const MAX_HEADER_BYTES: usize = 8 * 1024 * 1024;
pub const MAX_TOKENS: usize = 16_000_000;
pub const MAX_ENTITIES: usize = 1_000_000;
pub const MAX_NESTING: usize = 64;
pub const MAX_PREVIEW_PIXELS: u64 = 4_000_000;
/// Diagnostics kept while reading a document or resolving one drawing.
pub const MAX_DIAGNOSTICS: usize = 65_536;
