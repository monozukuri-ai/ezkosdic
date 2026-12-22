//! Resolve dimension/leader occurrences, including inverse associations.
//! Geometry remains separate from the nominal value and the displayed text.

use super::math::*;
use super::{Budget, Geometry, Problem, Segment, ShapeResult, Source};
use crate::{Document, Entity, Value};
use serde::Serialize;
use std::collections::HashSet;

#[derive(Debug, Serialize)]
pub struct Callout {
    pub kind: &'static str,
    pub source: Source,
    pub related_ids: Vec<u64>,
    pub parts: Vec<AnnotationPart>,
    pub measurements: Vec<Measurement>,
}

#[derive(Debug, Serialize)]
pub struct AnnotationPart {
    pub id: u64,
    pub role: &'static str,
    pub enabled: bool,
    pub annotated_curve: Option<u64>,
    pub symbol: Option<String>,
    pub text: Option<String>,
    /// Prefix, suffix, displayed dimension, tolerance or unit annotation.
    pub text_role: Option<String>,
    /// Origin/target on a dimension line, when supplied by the file.
    pub end_role: Option<String>,
    pub transform: Option<Transform>,
    pub flags: Vec<bool>,
}

#[derive(Debug, Serialize)]
pub struct Measurement {
    pub id: u64,
    pub characteristic_id: Option<u64>,
    pub value: f64,
    pub unit_id: u64,
    pub lower: Option<f64>,
    pub upper: Option<f64>,
    pub reference_points: Vec<Point>,
    pub direction: Option<Point>,
}

pub(super) fn record(e: &Entity) -> Option<&crate::Record> {
    e.record("DRAUGHTING_CALLOUT").or_else(|| {
        e.records.iter().find(|r| {
            matches!(
                r.name.as_str(),
                "DIMENSION_CURVE_DIRECTED_CALLOUT"
                    | "LEADER_DIRECTED_CALLOUT"
                    | "LINEAR_DIMENSION"
                    | "ANGULAR_DIMENSION"
                    | "DIAMETER_DIMENSION"
                    | "RADIUS_DIMENSION"
                    | "LEADER_DIRECTED_DIMENSION"
                    | "STRUCTURED_DIMENSION_CALLOUT"
                    | "DRAUGHTING_ELEMENTS"
            ) && r.parameters.iter().any(|x| x.list().is_some())
        })
    })
}

fn kind(e: &Entity) -> &'static str {
    for (name, kind) in [
        ("LINEAR_DIMENSION", "linear"),
        ("ANGULAR_DIMENSION", "angular"),
        ("RADIUS_DIMENSION", "radius"),
        ("DIAMETER_DIMENSION", "diameter"),
        ("LEADER_DIRECTED_DIMENSION", "leader_dimension"),
        ("LEADER_DIRECTED_CALLOUT", "leader"),
        ("DIMENSION_CURVE_DIRECTED_CALLOUT", "dimension"),
        ("STRUCTURED_DIMENSION_CALLOUT", "dimension_text"),
    ] {
        if e.record(name).is_some() {
            return kind;
        }
    }
    "callout"
}

pub(super) fn styled(e: &Entity) -> Option<(&[Value], u64)> {
    // In complex instances STYLED_ITEM supplies just its own two attributes.
    let r = e.record("STYLED_ITEM").or_else(|| {
        if e.complex {
            return None;
        }
        e.records.first().filter(|r| {
            matches!(
                r.name.as_str(),
                "DIMENSION_CURVE"
                    | "PROJECTION_CURVE"
                    | "LEADER_CURVE"
                    | "ANNOTATION_CURVE_OCCURRENCE"
                    | "ANNOTATION_TEXT_OCCURRENCE"
                    | "ANNOTATION_SYMBOL_OCCURRENCE"
                    | "DIMENSION_CURVE_TERMINATOR"
                    | "LEADER_TERMINATOR"
                    | "LEADER_CURVE_TERMINATOR"
                    | "TERMINATOR_SYMBOL"
            )
        })
    })?;
    let off = usize::from(r.list(0).is_none());
    Some((r.list(off)?, r.id(off + 1)?))
}

fn annotated(e: &Entity) -> Option<u64> {
    if let Some(r) = e.record("TERMINATOR_SYMBOL") {
        r.parameters.last()?.reference()
    } else {
        e.record("DIMENSION_CURVE_TERMINATOR")
            .or_else(|| e.record("LEADER_TERMINATOR"))
            .or_else(|| e.record("LEADER_CURVE_TERMINATOR"))?
            .id(3)
    }
}

fn marker(doc: &Document, target: &Entity) -> Option<(String, Transform)> {
    let symbol = target.record("DEFINED_SYMBOL")?;
    let name = doc
        .record(symbol.id(1)?, "PRE_DEFINED_TERMINATOR_SYMBOL")?
        .string(0)?
        .trim()
        .replace('_', " ")
        .to_ascii_lowercase();
    let loc = doc.record(symbol.id(2)?, "SYMBOL_TARGET")?;
    let tr = doc.axis(loc.id(1)?)?.scale(loc.number(2)?, loc.number(3)?);
    Some((name, tr))
}

fn part(doc: &Document, id: u64, tr: Transform) -> AnnotationPart {
    let entity = doc.entity(id);
    let has = |k: &str| entity.is_some_and(|e| e.record(k).is_some());
    let target = entity
        .and_then(styled)
        .and_then(|(_, t)| doc.entity(t))
        .or(entity);
    let line = entity.and_then(annotated);
    let text = target.and_then(|e| {
        let literal = e
            .record("TEXT_LITERAL")
            .or_else(|| e.record("TEXT_LITERAL_WITH_EXTENT"))?;
        literal.string(usize::from(!e.complex)).map(str::to_owned)
    });
    let symbol = target.and_then(|t| marker(doc, t)).or_else(|| {
        let shape = target?;
        let mapping = shape
            .record("ANNOTATION_SYMBOL")
            .or_else(|| shape.record("MAPPED_ITEM"))?;
        let (map_id, location) = super::scene::mapped(mapping)?;
        let map = doc.record(map_id, "SYMBOL_REPRESENTATION_MAP")?;
        let representation = doc.record(map.id(1)?, "DRAUGHTING_SYMBOL_REPRESENTATION")?;
        let transform = doc.symbol_transform(map.id(0)?, location)?;
        Some((
            representation.string(0).unwrap_or("custom").to_string(),
            transform,
        ))
    });
    let role = if has("PROJECTION_CURVE") {
        "extension_line"
    } else if has("DIMENSION_CURVE") {
        "dimension_line"
    } else if has("LEADER_CURVE") {
        "leader_line"
    } else if line.is_some() || symbol.is_some() {
        "terminator"
    } else if text.is_some() || has("ANNOTATION_TEXT_OCCURRENCE") {
        "text"
    } else if target.is_some_and(|t| t.record("CIRCLE").is_some()) {
        "balloon"
    } else {
        "annotation"
    };
    let name = entity
        .and_then(|e| {
            e.record("REPRESENTATION_ITEM")
                .or_else(|| e.records.first())
        })
        .and_then(|r| r.string(0))
        .unwrap_or_default();
    let flags: Vec<_> = name
        .split(';')
        .filter_map(|flag| match flag.trim() {
            "T" => Some(true),
            "F" => Some(false),
            _ => None,
        })
        .collect();
    let enabled = flags.is_empty() || flags.iter().any(|f| *f);
    let text_role = if text.is_some() && !name.is_empty() {
        Some(name.to_string())
    } else {
        None
    };
    let end_role = entity
        .and_then(|e| e.record("DIMENSION_CURVE_TERMINATOR"))
        .and_then(|r| r.parameters.last()?.text())
        .filter(|s| matches!(*s, "ORIGIN" | "TARGET"))
        .map(str::to_ascii_lowercase);
    let transform = symbol
        .as_ref()
        .map(|(_, matrix)| matrix.then(tr))
        .filter(|t| t.is_finite());
    AnnotationPart {
        id,
        role,
        annotated_curve: line,
        symbol: symbol.map(|s| s.0),
        text,
        text_role,
        end_role,
        transform,
        enabled,
        flags,
    }
}

fn measure(doc: &Document, id: u64) -> Option<(f64, u64)> {
    let e = doc.entity(id)?;
    let r = e
        .record("MEASURE_WITH_UNIT")
        .or_else(|| e.record("LENGTH_MEASURE_WITH_UNIT"))
        .or_else(|| e.record("PLANE_ANGLE_MEASURE_WITH_UNIT"))
        .or_else(|| e.record("MEASURE_REPRESENTATION_ITEM"))?;
    let [.., v, u] = r.parameters.as_slice() else {
        return None;
    };
    Some((v.number()?, u.reference()?))
}

fn incoming<'a>(
    doc: &'a Document,
    id: u64,
    name: &'a str,
) -> impl Iterator<Item = (u64, &'a crate::Record)> {
    doc.entity(id)
        .into_iter()
        .flat_map(|e| e.referenced_by.iter())
        .filter_map(move |&k| doc.record(k, name).map(|r| (k, r)))
}

fn measurement(doc: &Document, literal: &Entity, tr: Transform) -> Option<Measurement> {
    let mapping = literal.record("MAPPED_ITEM")?;
    let source = mapping.id(mapping.parameters.len().checked_sub(2)?)?;
    let map = doc.record(source, "REPRESENTATION_MAP")?;
    let shape = map.id(1)?;
    let id = map
        .id(0)
        .filter(|&id| measure(doc, id).is_some())
        .or_else(|| {
            doc.record(shape, "SHAPE_DIMENSION_REPRESENTATION")?
                .ids(1)
                .find(|&i| measure(doc, i).is_some())
        })?;
    let (value, unit_id) = measure(doc, id)?;
    let characteristic_id = incoming(doc, shape, "DIMENSIONAL_CHARACTERISTIC_REPRESENTATION")
        .find_map(|(_, r)| (r.id(1) == Some(shape)).then(|| r.id(0)).flatten());
    let tolerance = characteristic_id.and_then(|i| {
        incoming(doc, i, "PLUS_MINUS_TOLERANCE")
            .find_map(|(_, r)| doc.record(r.id(0)?, "TOLERANCE_VALUE"))
    });
    let bound = |n| {
        let (v, u) = measure(doc, tolerance?.id(n)?)?;
        (u == unit_id).then_some(v)
    };
    let mut reference_points = Vec::new();
    let mut direction = None;
    let aspect_item = |aspect: u64| {
        incoming(doc, aspect, "PROPERTY_DEFINITION").find_map(|(id, _)| {
            incoming(doc, id, "SHAPE_DEFINITION_REPRESENTATION")
                .find_map(|(_, r)| doc.record(r.id(1)?, "SHAPE_REPRESENTATION")?.ids(1).next())
        })
    };
    if let Some(characteristic) = characteristic_id.and_then(|i| doc.entity(i)) {
        let location = characteristic
            .record("SHAPE_ASPECT_RELATIONSHIP")
            .or_else(|| characteristic.record("DIMENSIONAL_LOCATION_WITH_PATH"))
            .or_else(|| characteristic.record("DIMENSIONAL_LOCATION"))
            .or_else(|| characteristic.record("ANGULAR_LOCATION"));
        if let Some(r) = location {
            let path = characteristic
                .record("DIMENSIONAL_LOCATION_WITH_PATH")
                .and_then(|r| r.parameters.last()?.reference());
            direction = path
                .and_then(aspect_item)
                .and_then(|i| doc.direction(i))
                .and_then(|v| unit(tr.vector(v)));
            for aspect in [r.id(2), r.id(3)].into_iter().flatten() {
                let point = aspect_item(aspect).and_then(|i| doc.point(i));
                if let Some(point) = point.map(|p| tr.point(p)).filter(|p| finite(*p)) {
                    reference_points.push(point);
                }
            }
        }
    }
    Some(Measurement {
        id,
        characteristic_id,
        value,
        unit_id,
        lower: bound(0),
        upper: bound(1),
        reference_points,
        direction,
    })
}

pub(super) fn resolve(
    doc: &Document,
    e: &Entity,
    source: Source,
    tr: Transform,
    budget: &mut Budget,
) -> ShapeResult<Callout> {
    let mut callout = Callout {
        kind: kind(e),
        source,
        related_ids: vec![],
        parts: vec![],
        measurements: vec![],
    };
    let mut seen = HashSet::new();
    let mut groups = vec![e.id];
    for &i in &e.referenced_by {
        budget.charge(1)?;
        if let Some(rel) = doc
            .record(i, "DRAUGHTING_CALLOUT_RELATIONSHIP")
            .or_else(|| doc.record(i, "DIMENSION_CALLOUT_RELATIONSHIP"))
        {
            if rel.id(2) != Some(e.id) || doc.record(i, "DIMENSION_PAIR").is_some() {
                continue;
            }
            if let Some(related) = rel.id(3).and_then(|id| doc.entity(id)) {
                if related.id != e.id
                    && matches!(kind(related), "dimension_text" | "callout")
                    && record(related).is_some()
                {
                    groups.push(related.id);
                }
            }
        }
    }
    for &group in &groups {
        let r = doc
            .entity(group)
            .and_then(record)
            .ok_or(Problem::Invalid("Missing callout group"))?;
        let members = r
            .parameters
            .iter()
            .find_map(Value::list)
            .ok_or(Problem::Invalid("Missing callout contents"))?;
        budget.charge(members.len())?;
        for item in members {
            let id = item
                .reference()
                .ok_or(Problem::Invalid("Invalid callout member"))?;
            if !seen.insert(id) {
                continue;
            }
            let child = part(doc, id, tr);
            if child.role == "text" {
                if let Some(m) = doc
                    .entity(id)
                    .and_then(styled)
                    .and_then(|(_, t)| doc.entity(t))
                    .and_then(|t| measurement(doc, t, tr))
                {
                    callout.measurements.push(m);
                }
            }
            callout.parts.push(child);
        }
    }
    callout.related_ids.extend_from_slice(&groups[1..]);
    // In a type-2 dimension there are two distinct curve occurrences,
    // one on either side of the label. Each can carry the same flag pair.
    let lines = callout
        .parts
        .iter()
        .filter(|p| p.role == "dimension_line")
        .count();
    if lines == 2 {
        for (i, p) in callout
            .parts
            .iter_mut()
            .filter(|p| p.role == "dimension_line")
            .enumerate()
        {
            if p.flags.len() == 2 {
                p.enabled = p.flags[i];
            }
        }
    }
    // The terminators belong to the curve through an inverse reference.
    // A second explicit reference in the callout is not a second arrow.
    for n in 0..callout.parts.len() {
        let item = &callout.parts[n];
        if !matches!(item.role, "dimension_line" | "leader_line" | "annotation") {
            continue;
        }
        let id = item.id;
        if let Some(entity) = doc.entity(id) {
            budget.charge(entity.referenced_by.len())?;
            for &other in &entity.referenced_by {
                if doc.entity(other).and_then(annotated) == Some(id) && seen.insert(other) {
                    callout.parts.push(part(doc, other, tr));
                }
            }
        }
    }
    // A single continuous line remains visible with either endpoint
    // enabled. Each associated terminator follows its own endpoint flag.
    let mut visibility = std::collections::HashMap::new();
    for line in callout.parts.iter().filter(|p| p.role == "dimension_line") {
        let ends = if lines == 1 && line.flags.len() == 2 {
            [line.flags[0], line.flags[1]]
        } else {
            [line.enabled; 2]
        };
        visibility.insert(line.id, (ends, 0_usize));
    }
    for p in &mut callout.parts {
        if let Some((ends, index)) = p.annotated_curve.and_then(|id| visibility.get_mut(&id)) {
            let end = match p.end_role.as_deref() {
                Some("origin") => 0,
                Some("target") => 1,
                _ => (*index).min(1),
            };
            p.enabled &= ends[end];
            *index += 1;
        }
    }
    if callout.kind == "leader" && callout.parts.iter().any(|p| p.role == "balloon") {
        callout.kind = "balloon_leader";
    }
    if callout.parts.is_empty() {
        return Err(Problem::Invalid("Empty callout"));
    }
    Ok(callout)
}

/// Predefined glyphs use the local +X axis at their endpoint. Use the
/// specified 7.5 x 2.5 arrow and the 2.5-wide box, dot and oblique tick.
pub(super) fn terminator(doc: &Document, e: &Entity, tr: Transform) -> ShapeResult<Vec<Geometry>> {
    use Problem::{Invalid, Unsupported};
    let (name, frame) = marker(doc, e).ok_or(Invalid("Missing terminator frame"))?;
    let m = frame.then(tr);
    if !m.is_finite() || det(m.x(), m.y()) == 0. {
        return Err(Invalid("Singular terminator transform"));
    }
    let path = |pts: &[Point], closed| -> ShapeResult<Geometry> {
        let points: Vec<_> = pts.iter().map(|p| m.point(*p)).collect();
        if !points.iter().copied().all(finite) {
            return Err(Invalid("Invalid terminator extent"));
        }
        Ok(Geometry::Polyline { points, closed })
    };
    // Controlled 1.1 viewer comparisons show twice the open-arrow width
    // and a 2.5-wide diagonal tick. The 1.2 diagrams dimension the tick
    // along its length and give the open arrow a total width of 2.5.
    let legacy = doc.info.version.as_deref() == Some("1.1");
    let half = if legacy { 2.5 } else { 1.25 };
    let boundary = match name.as_str() {
        "open arrow" => path(&[[-7.5, half], [0., 0.], [-7.5, -half]], false)?,
        "filled arrow" | "unfilled arrow" | "blanked arrow" => {
            path(&[[0., 0.], [-7.5, 1.25], [-7.5, -1.25], [0., 0.]], true)?
        }
        "filled box" | "blanked box" => path(
            &[
                [-1.25, -1.25],
                [1.25, -1.25],
                [1.25, 1.25],
                [-1.25, 1.25],
                [-1.25, -1.25],
            ],
            true,
        )?,
        "filled dot" | "blanked dot" | "dimension origin" => {
            super::curves::placed_conic(m.scale(1.25, 1.25), 0., std::f64::consts::TAU, true)?
        }
        "slash" => {
            let l = if legacy {
                1.25
            } else {
                1.25 * std::f64::consts::FRAC_1_SQRT_2
            };
            let (start, end) = (m.point([-l, -l]), m.point([l, l]));
            if !finite(start) || !finite(end) {
                return Err(Invalid("Invalid slash extent"));
            }
            Geometry::Line { start, end }
        }
        "integral symbol" => {
            use std::f64::consts::{FRAC_PI_4, PI};
            // Fit two tangent circular arcs, each with a 7.5-unit chord
            // at 45 degrees. The 1.2 diagram gives 2.5 total transverse span.
            let radius: f64 = if legacy { 7.5 } else { 6.25 };
            let delta = 2. * (3.75 / radius).asin();
            let phi = delta / 2. - FRAC_PI_4;
            let arc = |side: f64, t: f64, span: f64| {
                let center = mul([phi.cos(), phi.sin()], side * radius);
                let frame = Transform::frame(center, [radius, 0.], [0., radius]).then(m);
                super::curves::placed_conic(frame, t, span, false)
            };
            return Ok(vec![
                arc(-1., phi - delta, delta)?,
                arc(1., phi + PI, -delta)?,
            ]);
        }
        _ => return Err(Unsupported("Unknown terminator symbol")),
    };
    if name.starts_with("filled ") {
        Ok(vec![Geometry::Fill {
            loops: vec![vec![Segment {
                id: e.id,
                geometry: boundary,
            }]],
            closed: true,
            reordered_loops: 0,
            pattern: None,
            pattern_lines: vec![],
        }])
    } else {
        Ok(vec![boundary])
    }
}
