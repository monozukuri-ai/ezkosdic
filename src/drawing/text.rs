use serde::Serialize;

use super::math::*;
use super::{Problem::Invalid, ShapeResult, Style};
use crate::{Document, Entity, Record, Value};

#[derive(Clone, Debug, Serialize)]
pub struct TextAttribute {
    pub tag: String,
    pub prompt: String,
    pub visible: bool,
    pub constant: bool,
}

// The occurrence marks the special entity. Only its literal's name
// contains the tag, prompt and flags (KOSDIC 1.2, Attribute_text_string).
pub(super) fn attribute(occurrence: &str, target: &Entity) -> Option<TextAttribute> {
    let (_, marker) = occurrence.rsplit_once(';')?;
    if !marker.eq_ignore_ascii_case("Attribute_text_string") {
        return None;
    }
    let name = if target.complex {
        target.record("REPRESENTATION_ITEM")
    } else {
        target
            .record("TEXT_LITERAL_WITH_EXTENT")
            .or_else(|| target.record("TEXT_LITERAL"))
    }?
    .string(0)?;
    let (fields, constant) = name.rsplit_once(';')?;
    let (fields, visible) = fields.rsplit_once(';')?;
    let (tag, prompt) = fields.split_once(';')?;
    let flag = |s: &str| match s {
        "T" => Some(true),
        "F" => Some(false),
        _ => None,
    };
    Some(TextAttribute {
        tag: tag.to_owned(),
        prompt: prompt.to_owned(),
        visible: flag(visible)?,
        constant: flag(constant)?,
    })
}

#[derive(Clone, Debug, Serialize)]
pub struct Text {
    pub text: String,
    pub name: String,
    pub attribute: Option<TextAttribute>,
    pub insert: Point,
    pub height: f64,
    pub width_factor: f64,
    pub rotation: f64,
    pub slant: f64,
    pub spacing: Option<f64>,
    pub alignment: String,
    pub path: String,
    pub font: Option<String>,
    pub style_name: Option<String>,
    pub extent: Option<Point>,
    pub mirrored: bool,
    pub mirror_direction: Option<Point>,
    pub transform: Transform,
}

fn font(doc: &Document, id: u64) -> Option<String> {
    let font = doc
        .record(id, "EXTERNALLY_DEFINED_TEXT_FONT")
        .or_else(|| doc.record(id, "PRE_DEFINED_TEXT_FONT"))?;
    match font.parameters.first()? {
        Value::Typed(t) => t.string(0).map(str::to_owned),
        value => value.text().map(str::to_owned),
    }
}

fn characteristic(r: &Record, key: &str) -> Option<f64> {
    r.parameters.last()?.list()?.iter().find_map(|v| match v {
        Value::Typed(t) if t.name == key => t.number(0),
        _ => None,
    })
}

pub(super) fn resolve(
    doc: &Document,
    id: u64,
    transform: Transform,
    style: &Style,
    attribute: Option<TextAttribute>,
) -> ShapeResult<Text> {
    let item = doc.entity(id).ok_or(Invalid("Missing text literal"))?;
    let extended = item.record("TEXT_LITERAL_WITH_EXTENT");
    let literal = item
        .record("TEXT_LITERAL")
        .or(extended)
        .ok_or(Invalid("Invalid text literal"))?;
    // Simple TEXT_LITERAL_WITH_EXTENT includes both the inherited name and
    // the extent. A complex instance stores these on separate records.
    let offset = usize::from(!item.complex);
    let name = if item.complex {
        item.record("REPRESENTATION_ITEM").and_then(|r| r.string(0))
    } else {
        literal.string(0)
    };
    let text = literal
        .string(offset)
        .ok_or(Invalid("Missing text content"))?;
    let axis = literal
        .id(offset + 1)
        .and_then(|i| doc.axis(i))
        .ok_or(Invalid("Invalid text placement"))?;
    let matrix = axis.then(transform);
    let (sx, sy) = (length(matrix.x()), length(matrix.y()));
    let extent = extended
        .and_then(|e| e.parameters.last()?.reference())
        .and_then(|i| doc.record(i, "PLANAR_EXTENT"))
        .and_then(|r| Some([r.number(1)? * sx, r.number(2)? * sy]));
    let style_item = style.text_style_id.and_then(|i| doc.entity(i));
    let style_name = style_item
        .and_then(|e| e.record("TEXT_STYLE"))
        .and_then(|r| r.string(0));
    let box_char = style_item.and_then(|e| e.record("TEXT_STYLE_WITH_BOX_CHARACTERISTICS"));
    let value = |name| box_char.and_then(|r| characteristic(r, name));
    let height = value("BOX_HEIGHT")
        .map(|v| v * sy)
        .filter(|v| *v > 0.)
        .or_else(|| extent.map(|s| s[1]))
        .filter(|v| v.is_finite() && *v > 0.)
        .ok_or(Invalid("Missing or non-positive character height"))?;
    let width_factor = value("BOX_WIDTH")
        .filter(|v| *v > 0.)
        .map(|v| v * sx / height)
        .unwrap_or(sx / sy);
    let spacing = style_item
        .and_then(|e| e.record("TEXT_STYLE_WITH_SPACING"))
        .and_then(|r| r.parameters.last()?.number())
        .map(|n| n * sx);
    let mirror_direction = style_item
        .and_then(|e| e.record("TEXT_STYLE_WITH_MIRROR"))
        .and_then(|r| r.parameters.last()?.reference())
        .and_then(|i| doc.record(i, "AXIS2_PLACEMENT_2D"))
        .and_then(|r| r.id(2))
        .and_then(|i| doc.record(i, "DIRECTION"))
        .and_then(pair);
    if !matrix.is_finite()
        || !width_factor.is_finite()
        || extent.is_some_and(|p| !finite(p))
        || spacing.is_some_and(|v| !v.is_finite())
    {
        return Err(Invalid("Invalid transformed text"));
    }
    Ok(Text {
        name: name.unwrap_or_default().to_owned(),
        attribute,
        text: text.to_owned(),
        insert: matrix.origin(),
        height,
        width_factor,
        spacing,
        slant: value("BOX_SLANT_ANGLE").unwrap_or(0.),
        rotation: angle(matrix.x()) + value("BOX_ROTATE_ANGLE").unwrap_or(0.),
        alignment: literal
            .string(offset + 2)
            .unwrap_or("baseline left")
            .to_ascii_lowercase(),
        path: literal
            .string(offset + 3)
            .unwrap_or("RIGHT")
            .to_ascii_lowercase(),
        font: literal.id(offset + 4).and_then(|i| font(doc, i)),
        style_name: style_name.map(str::to_owned),
        extent,
        mirrored: det(matrix.x(), matrix.y()) < 0.,
        mirror_direction,
        transform: matrix,
    })
}
