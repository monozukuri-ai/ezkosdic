use std::collections::{BTreeMap, HashMap};
use std::ops::Range;

use stepq::{
    model::Graph,
    p21::{self, Lexer, TokenKind},
};

use crate::container::{self, Input};
use crate::decoder::Decoder;
use crate::{
    preview, Document, Entity, Error, Field, Info, Options, Record, Result, Value, MAX_ENTITIES,
    MAX_HEADER_BYTES, MAX_NESTING, MAX_TOKENS,
};

struct HeaderBounds {
    end: usize,
    management: Option<Range<usize>>,
}

// Use the Part 21 lexer even for sniffing. A comment or quoted string may
// contain any of the section keywords, a semicolon or a schema name.
fn check_limits(stp: &[u8], only_header: bool) -> Result<HeaderBounds> {
    let mut depth = 0usize;
    let mut assignment_count = 0;
    let mut first_field = None;
    let mut end_section = None;
    let mut header = None;
    let mut after_end = false;
    for (i, token) in Lexer::new(stp).enumerate() {
        if i >= MAX_TOKENS {
            return Err(Error::Limit("tokens"));
        }
        let token = token?;
        if header.is_none() && token.span.end > MAX_HEADER_BYTES {
            return Err(Error::Limit("header size"));
        }
        match token.kind {
            TokenKind::LeftParen => {
                depth += 1;
                if depth > MAX_NESTING {
                    return Err(Error::Limit("parameter nesting"));
                }
            }
            TokenKind::RightParen => depth = depth.saturating_sub(1),
            TokenKind::Equals => {
                assignment_count += 1;
                if assignment_count > MAX_ENTITIES {
                    return Err(Error::Limit("entity count"));
                }
            }
            TokenKind::UserKeyword if header.is_none() && depth == 0 => {
                first_field.get_or_insert(token.span.start);
            }
            TokenKind::Keyword if depth == 0 => {
                let name = token.span.slice(stp);
                if header.is_none() && name.eq_ignore_ascii_case(b"ENDSEC") {
                    end_section = Some(token.span.start);
                }
                after_end = name.eq_ignore_ascii_case(b"END-ISO-10303-21");
            }
            TokenKind::Semicolon if depth == 0 => {
                if header.is_none() {
                    if let Some(at) = end_section {
                        header = Some(HeaderBounds {
                            end: token.span.end,
                            management: first_field.map(|start| start..at),
                        });
                        if only_header {
                            break;
                        }
                    }
                }
                if after_end {
                    if !stp[token.span.end..]
                        .iter()
                        .all(|b| b.is_ascii_whitespace() || *b == 0)
                    {
                        return Err(Error::Data("trailing data after END-ISO-10303-21".into()));
                    }
                    break;
                }
            }
            _ => {}
        }
    }
    header.ok_or_else(|| Error::Header("missing HEADER or ENDSEC".into()))
}

fn version(organization: &[Value], prefix: &str) -> Option<String> {
    organization.iter().filter_map(Value::text).find_map(|s| {
        let (key, value) = s.split_once(':')?;
        (prefix.eq_ignore_ascii_case(key.trim()) && !value.trim().is_empty())
            .then(|| value.trim().to_owned())
    })
}

fn required<'a>(
    header: &'a [Record],
    name: &str,
    required: bool,
    decoder: &mut Decoder,
) -> Result<Option<&'a Record>> {
    let mut matches = header.iter().filter(|r| r.name == name);
    let found = matches.next();
    if matches.next().is_some() {
        return Err(Error::Header(format!("duplicate {name}")));
    }
    if found.is_none() {
        if required {
            return Err(Error::Header(format!("missing {name}")));
        }
        decoder.warn("missing-header", format!("Missing {name}"), None, None)?;
    }
    Ok(found)
}

fn header_info(
    input: &Input,
    header: &[Record],
    bounds: &HeaderBounds,
    decoder: &mut Decoder,
    options: Options,
) -> Result<(Info, Option<Vec<u8>>)> {
    let schema = required(header, "FILE_SCHEMA", true, decoder)?
        .filter(|r| r.parameters.len() == 1)
        .and_then(|r| r.list(0));
    if !matches!(schema,Some([Value::String(s)]) if s.trim().eq_ignore_ascii_case("KOSDIC")) {
        return Err(Error::Header("FILE_SCHEMA must identify KOSDIC".into()));
    }
    required(header, "FILE_DESCRIPTION", options.strict, decoder)?;
    let file = required(header, "FILE_NAME", options.strict, decoder)?;
    let org = file.and_then(|r| r.list(3)).unwrap_or(&[]);
    let standard = version(org, "KOSDIC");
    match standard.as_deref() {
        Some("1.1" | "1.2") => {}
        Some(s) => decoder.warn(
            "unverified-version",
            format!("Unverified KOSDIC version {s}"),
            None,
            None,
        )?,
        None => decoder.warn(
            "missing-version",
            "No KOSDIC version in FILE_NAME.organization",
            None,
            None,
        )?,
    }
    let mut group = None;
    let mut metadata = Vec::new();
    let mut has_preview = false;
    let mut png = None;
    let mut preview_size = None;
    for r in header.iter().filter(|r| r.name.starts_with('!')) {
        if r.parameters.is_empty() {
            group = Some(r.name.clone());
            continue;
        }
        let Some(key) = r.string(0) else { continue };
        let is_preview = r.name == "!DP" && key == "도면미리보기";
        if is_preview {
            has_preview = true;
            if options.preview && png.is_none() {
                match preview::decode(r.string(1).unwrap_or_default()) {
                    Ok(decoded) => {
                        preview_size = Some(decoded.size);
                        png = Some(decoded.png);
                    }
                    Err(message) => decoder.warn("invalid-preview", message, None, None)?,
                }
            }
        }
        metadata.push(Field {
            group: group.clone(),
            record: r.name.clone(),
            key: key.to_owned(),
            value: r.string(1).filter(|_| !is_preview).map(str::to_owned),
            sequence: r.string(2).map(str::to_owned),
            user_id: r.string(3).map(str::to_owned),
        });
    }
    let trailer_matches = (!input.tail.is_empty()).then(|| {
        let body = input
            .tail
            .strip_prefix(b"FILE_SCHEMA\r\n")
            .and_then(|s| s.strip_suffix(b"ENDSEC\r\n"));
        body.is_some_and(|b| {
            bounds
                .management
                .as_ref()
                .is_some_and(|range| b == &input.stp[range.clone()])
        })
    });
    if trailer_matches == Some(false) {
        decoder.warn(
            "trailer-mismatch",
            "CAB trailer differs from the STP header; using the STP header",
            None,
            None,
        )?;
    }
    Ok((
        Info {
            container: if input.member.is_some() { "kos" } else { "stp" },
            member: input.member.clone(),
            stp_size: input.stp.len(),
            trailer_size: input.tail.len(),
            trailer_matches,
            schema: "KOSDIC".into(),
            version: standard,
            library_version: version(org, "KOSDIC Library"),
            name: file.and_then(|r| r.string(0)).map(str::to_owned),
            timestamp: file.and_then(|r| r.string(1)).map(str::to_owned),
            originating_system: file.and_then(|r| r.string(5)).map(str::to_owned),
            encoding: decoder.encoding(),
            metadata,
            has_preview,
            preview_size,
            checked: "header",
            entity_count: None,
            complex_count: None,
            reference_count: None,
            record_counts: BTreeMap::new(),
            diagnostics: vec![],
        },
        png,
    ))
}

/// Check the container and header only. A complete DATA section is not
/// required. No reference or drawing validation is implied by this result.
pub fn inspect(data: Vec<u8>, options: Options) -> Result<Info> {
    let input = container::open(data)?;
    let bounds = check_limits(&input.stp, true)?;
    let mut bytes = input.stp[..bounds.end].to_vec();
    bytes.extend_from_slice(b"\nEND-ISO-10303-21;");
    let exchange = p21::parse(&bytes)?;
    let mut decoder = Decoder::new(options.encoding);
    let header = exchange
        .header()
        .map(|r| decoder.record(r, None))
        .collect::<Result<Vec<_>>>()?;
    let (mut info, _) = header_info(&input, &header, &bounds, &mut decoder, options)?;
    info.diagnostics = decoder.diagnostics;
    Ok(info)
}

/// Parse a complete KOS or STP byte stream. Offsets, repeated references
/// and unknown records are retained, including in recovery mode.
pub fn parse(data: Vec<u8>, options: Options) -> Result<Document> {
    let input = container::open(data)?;
    let bounds = check_limits(&input.stp, false)?;
    let exchange = p21::parse(&input.stp)?;
    let mut decoder = Decoder::new(options.encoding);
    let header = exchange
        .header()
        .map(|r| decoder.record(r, None))
        .collect::<Result<Vec<_>>>()?;
    let (mut info, preview_png) = header_info(&input, &header, &bounds, &mut decoder, options)?;
    if exchange.sections().len() == 0 {
        return Err(Error::Data("missing DATA section".into()));
    }
    if !exchange.external_references().is_empty() {
        return Err(Error::Data(
            "external STEP references are unsupported".into(),
        ));
    }
    let graph = if options.strict {
        Graph::new(exchange)?
    } else {
        Graph::build(exchange)
    };
    for &(index, to) in graph.unresolved() {
        let from = graph.instance(index);
        decoder.warn(
            "unresolved-reference",
            format!("Undefined reference #{to}"),
            Some(from.id),
            Some(from.span.start),
        )?;
    }
    let ex = graph.exchange();
    let mut index = HashMap::with_capacity(graph.len());
    let mut entities = Vec::with_capacity(graph.len());
    let mut reference_count = 0;
    let mut complex_count = 0;
    for (n, inst) in ex.instances().iter().enumerate() {
        let records = ex
            .records(inst)
            .map(|r| decoder.record(r, Some(inst.id)))
            .collect::<Result<Vec<_>>>()?;
        for r in &records {
            *info.record_counts.entry(r.name.clone()).or_default() += 1;
        }
        let references = ex.references(inst).collect::<Vec<_>>();
        reference_count += references.len();
        complex_count += usize::from(inst.is_complex());
        index.insert(inst.id, n);
        entities.push(Entity {
            id: inst.id,
            complex: inst.is_complex(),
            records,
            start: inst.span.start,
            end: inst.span.end,
            references,
            referenced_by: graph
                .referenced_by(n)
                .iter()
                .map(|&j| graph.instance(j).id)
                .collect(),
        });
    }
    info.encoding = decoder.encoding();
    info.entity_count = Some(entities.len());
    info.complex_count = Some(complex_count);
    info.reference_count = Some(reference_count);
    info.checked = if graph.unresolved().is_empty() {
        "references"
    } else {
        "partial"
    };
    info.diagnostics = decoder.diagnostics;
    Ok(Document {
        info,
        header,
        entities,
        index,
        stp: input.stp,
        trailer: input.tail,
        preview_png,
    })
}
