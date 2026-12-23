use crate::{Diagnostic, Encoding, Error, Record, Result, Value, MAX_DIAGNOSTICS};
use encoding_rs::EUC_KR;
use std::borrow::Cow;
use stepq::p21::{decode_string, Literal, Param, Span};

pub(crate) struct Decoder {
    encoding: Encoding,
    has_utf8: bool,
    has_korean: bool,
    pub diagnostics: Vec<Diagnostic>,
}

impl Decoder {
    pub fn new(encoding: Encoding) -> Self {
        Self {
            encoding,
            has_utf8: false,
            has_korean: false,
            diagnostics: Vec::new(),
        }
    }
    pub fn encoding(&self) -> &'static str {
        match (self.has_utf8, self.has_korean) {
            (false, false) => "ascii",
            (true, false) => "utf-8",
            (false, true) => "cp949",
            (true, true) => "mixed",
        }
    }
    pub fn warn(
        &mut self,
        code: &'static str,
        message: impl Into<String>,
        id: Option<u64>,
        offset: Option<usize>,
    ) -> Result<()> {
        if self.diagnostics.len() >= MAX_DIAGNOSTICS {
            return Err(Error::Limit("read diagnostics"));
        }
        let mut diag = Diagnostic::new(code, message, id);
        diag.offset = offset;
        self.diagnostics.push(diag);
        Ok(())
    }
    fn string(
        &mut self,
        literal: Literal<'_>,
        id: Option<u64>,
        kosdic_text: bool,
    ) -> Result<String> {
        let raw = literal.text();
        let mut data = Cow::Borrowed(raw);
        if !raw.is_ascii() {
            let utf = std::str::from_utf8(raw);
            if !matches!(self.encoding, Encoding::Cp949) && utf.is_ok() {
                self.has_utf8 = true;
            } else if let Some(decoded) = (!matches!(self.encoding, Encoding::Utf8))
                .then(|| EUC_KR.decode_without_bom_handling_and_without_replacement(raw))
                .flatten()
            {
                self.has_korean = true;
                data = Cow::Owned(decoded.into_owned().into_bytes());
            } else {
                self.warn(
                    "undecodable-string",
                    "Invalid bytes in STEP string; original bytes retained",
                    id,
                    Some(literal.span().start),
                )?;
                data = Cow::Owned(String::from_utf8_lossy(raw).into_owned().into_bytes());
            }
        }
        // Physical line breaks may occur even in the middle of a hex directive.
        if data.iter().any(|b| matches!(b, b'\r' | b'\n')) {
            data.to_mut().retain(|b| !matches!(b, b'\r' | b'\n'));
        }
        if kosdic_text && data.windows(2).any(|s| s == b"\\\\") {
            data = Cow::Owned(normalize_directives(&data));
        }
        let decoded = decode_string(
            &data,
            Span {
                start: 0,
                end: data.len(),
            },
        );
        match decoded {
            Ok(s) => Ok(s.into_owned()),
            Err(_) => {
                self.warn(
                    "invalid-string-escape",
                    "Invalid STEP escape; value preserved literally",
                    id,
                    Some(literal.span().start),
                )?;
                Ok(String::from_utf8_lossy(&raw[1..raw.len() - 1]).into_owned())
            }
        }
    }
    pub fn record(&mut self, r: stepq::p21::Record<'_>, id: Option<u64>) -> Result<Record> {
        self.record_in_context(r, id, false)
    }
    fn record_in_context(
        &mut self,
        r: stepq::p21::Record<'_>,
        id: Option<u64>,
        text_identifier: bool,
    ) -> Result<Record> {
        let name = String::from_utf8_lossy(r.name()).to_ascii_uppercase();
        let kosdic_text = (text_identifier && name == "IDENTIFIER")
            || name.starts_with('!')
            || matches!(
                name.as_str(),
                "TEXT_LITERAL_WITH_EXTENT"
                    | "TEXT_LITERAL"
                    | "TEXT_STYLE"
                    | "TEXT_STYLE_WITH_BOX_CHARACTERISTICS"
                    | "TEXT_STYLE_WITH_SPACING"
                    | "TEXT_STYLE_WITH_MIRROR"
                    | "STYLED_ITEM"
                    | "MAPPED_ITEM"
                    | "REPRESENTATION_ITEM"
                    | "PRESENTATION_LAYER_ASSIGNMENT"
                    | "DRAUGHTING_MODEL"
                    | "EXTERNALLY_DEFINED_TEXT_FONT"
                    | "PRE_DEFINED_TEXT_FONT"
                    | "DRAUGHTING_TITLE"
            );
        let parameters = r
            .params()
            .map(|p| self.value(p, id, kosdic_text))
            .collect::<Result<_>>()?;
        Ok(Record { name, parameters })
    }
    fn value(&mut self, p: Param<'_>, id: Option<u64>, kosdic_text: bool) -> Result<Value> {
        Ok(match p {
            Param::Unset => Value::Unset,
            Param::Derived => Value::Derived,
            Param::Integer(n) => Value::Integer(
                n.to_i64()
                    .ok_or_else(|| Error::Data("integer out of range".into()))?,
            ),
            Param::Real(n) => Value::Real(
                n.to_f64()
                    .filter(|x| x.is_finite())
                    .ok_or_else(|| Error::Data("non-finite or invalid number".into()))?,
            ),
            Param::String(s) => Value::String(self.string(s, id, kosdic_text)?),
            Param::Enumeration(v) => {
                Value::Enumeration(v.enumeration().unwrap_or_default().to_ascii_uppercase())
            }
            Param::Binary(v) => Value::Binary(String::from_utf8_lossy(v.text()).into_owned()),
            Param::Reference(n) => Value::Reference(n),
            Param::Typed(t) => {
                Value::Typed(Box::new(self.record_in_context(t, id, kosdic_text)?))
            }
            Param::List(ps) => Value::List(
                ps.map(|p| self.value(p, id, kosdic_text))
                    .collect::<Result<_>>()?,
            ),
            _ => Value::Other(
                String::from_utf8_lossy(
                    p.literal()
                        .ok_or_else(|| Error::Data("unsupported parameter".into()))?
                        .text(),
                )
                .into_owned(),
            ),
        })
    }
}

// KOSCAD doubles both delimiters in some Unicode runs. Restrict this
// compatibility rule to complete runs only. Do not recursively unescape
// arbitrary strings or backslashes in file paths.
fn normalize_directives(input: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(input.len());
    let mut i = 0;
    while i < input.len() {
        let rest = &input[i..];
        if rest.starts_with(br"\\X2\\") || rest.starts_with(br"\\X4\\") {
            let n = rest[6..]
                .iter()
                .take_while(|c| c.is_ascii_hexdigit())
                .count();
            let width = if rest[3] == b'2' { 4 } else { 8 };
            if n > 0 && n % width == 0 && rest[6 + n..].starts_with(br"\\X0\\") {
                out.extend_from_slice(&[b'\\', b'X', rest[3], b'\\']);
                out.extend_from_slice(&rest[6..6 + n]);
                out.extend_from_slice(b"\\X0\\");
                i += 12 + n;
                continue;
            }
        }
        out.push(input[i]);
        i += 1;
    }
    out
}
