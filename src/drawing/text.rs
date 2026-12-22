use serde::Serialize;
use std::cell::Cell;
use std::collections::HashMap;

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

#[derive(Default)]
pub(super) struct AttributeValues<'a> {
    by_tag: HashMap<String, Assignments<'a>>,
}

#[derive(Default)]
struct Assignments<'a> {
    values: Vec<(usize, &'a str)>,
    next: Cell<usize>,
}

pub(super) enum Label<'a> {
    Literal,
    Tag,
    Assigned(&'a str),
}

pub(super) fn label<'a>(
    attribute: Option<&TextAttribute>,
    bindings: Option<&AttributeValues<'a>>,
    viewer_position: Option<usize>,
) -> Label<'a> {
    let Some(attr) = attribute else {
        return Label::Literal;
    };
    let values = bindings.and_then(|b| b.by_tag.get(&attr.tag.trim().to_lowercase()));
    if let Some(position) = viewer_position {
        // Viewer 1.3.001 uses the last matching pair up to the model
        // item's position, including intervening non-attribute items.
        // An unplaced definition displays its tags, even for constants.
        if bindings.is_some() && attr.constant {
            return Label::Literal;
        }
        return values
            .and_then(|a| {
                let n = a.values.partition_point(|&(i, _)| i <= position);
                n.checked_sub(1).map(|i| a.values[i].1)
            })
            .map_or(Label::Tag, Label::Assigned);
    }
    // For drawing data, bind equal tags in occurrence order. Ordinary
    // text between two attributes must not consume a value.
    let Some(assignments) = values else {
        return Label::Literal;
    };
    let i = assignments.next.get();
    if i + 1 < assignments.values.len() {
        assignments.next.set(i + 1);
    }
    if attr.constant {
        Label::Literal
    } else {
        Label::Assigned(assignments.values[i].1)
    }
}

// Attribute_subfigure_locate, items 12-13. The 1.2 exchange diagram
// uses "Tag:value;Tag:value", while KOSCAD also emits "Tag;value;Tag;value".
// Preserve empty values and the order of repeated assignments.
pub(super) fn attribute_values(name: &str, viewer: bool) -> AttributeValues<'_> {
    let mut values = AttributeValues::default();
    let mut position = 0;
    let mut bind = |tag: &str, value| {
        if !tag.trim().is_empty() {
            values
                .by_tag
                .entry(tag.trim().to_lowercase())
                .or_default()
                .values
                .push((position, value));
        }
        position += 1;
    };
    // The viewer reads alternating fields even for 1.2 files. The
    // standard reader additionally supports the exchange diagram form.
    if !viewer && name.split_terminator(';').all(|s| s.contains(':')) {
        for (tag, value) in name.split_terminator(';').filter_map(|s| s.split_once(':')) {
            bind(tag, value.trim());
        }
    } else {
        let mut parts = name.split(';');
        while let Some(tag) = parts.next() {
            let Some(value) = parts.next() else {
                if !tag.is_empty() {
                    return AttributeValues::default();
                }
                break;
            };
            bind(tag, value);
        }
    }
    values
}

#[derive(Clone, Debug, Serialize)]
pub struct Text {
    pub text: String,
    pub literal: Option<String>,
    pub name: String,
    pub attribute: Option<TextAttribute>,
    pub insert: Point,
    pub height: f64,
    pub width_factor: f64,
    pub rotation: f64,
    pub slant: f64,
    pub box_slant: f64,
    pub box_rotation: f64,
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

pub(super) fn style_record(item: &Entity) -> Option<&Record> {
    // A single subtype stores the inherited name and appearance first.
    // Combined styles have a separate TEXT_STYLE record for these fields.
    if item.complex {
        return item.record("TEXT_STYLE");
    }
    item.records.first().filter(|r| {
        matches!(
            r.name.as_str(),
            "TEXT_STYLE"
                | "TEXT_STYLE_WITH_BOX_CHARACTERISTICS"
                | "TEXT_STYLE_WITH_SPACING"
                | "TEXT_STYLE_WITH_MIRROR"
        )
    })
}

pub(super) fn collected(item: &Entity) -> Option<&[Value]> {
    let record = item
        .record("COMPOSITE_TEXT")
        .or_else(|| item.record("COMPOSITE_TEXT_WITH_EXTENT"))?;
    Some(record.list(usize::from(!item.complex)).unwrap_or_default())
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
    label: Label<'_>,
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
    let original = literal
        .string(offset)
        .ok_or(Invalid("Missing text content"))?;
    let text = match label {
        Label::Literal => original,
        Label::Tag => attribute.as_ref().map_or(original, |a| a.tag.as_str()),
        Label::Assigned(value) => value,
    };
    let axis = literal
        .id(offset + 1)
        .and_then(|i| doc.axis(i))
        .ok_or(Invalid("Invalid text placement"))?;
    let matrix = axis.then(transform);
    let style_item = style.text_style_id.and_then(|i| doc.entity(i));
    let style_name = style_item.and_then(style_record).and_then(|r| r.string(0));
    let box_char = style_item.and_then(|e| e.record("TEXT_STYLE_WITH_BOX_CHARACTERISTICS"));
    let value = |name| box_char.and_then(|r| characteristic(r, name));
    let mirror_direction = style_item
        .and_then(|e| e.record("TEXT_STYLE_WITH_MIRROR"))
        .and_then(|r| r.parameters.last()?.reference())
        .and_then(|i| doc.record(i, "AXIS2_PLACEMENT_2D"))
        .and_then(|r| r.id(2))
        .and_then(|i| doc.record(i, "DIRECTION"))
        .and_then(pair);
    // A rotated label inside a non-uniformly scaled INSERT can be sheared.
    // Project the transformed up vector onto the baseline and its normal.
    // Its normal component is the cap height scale, the other is obliquity.
    // The text rotation is mapped to the placement's direction (KOSDIC
    // 1.2, Text_string, item 12). The box angle is not another rotation
    // of that baseline.
    let mut x = matrix.x();
    let mut y = matrix.y();
    // KOSDIC uses the raw pair as horizontal and vertical flags. This
    // direction must not be normalized, in particular for (1, 1).
    if let Some([mx, my]) = mirror_direction {
        if matches!(mx, 0. | 1.) && matches!(my, 0. | 1.) {
            if mx == 1. {
                x = mul(x, -1.);
            }
            if my == 1. {
                y = mul(y, -1.);
            }
        }
    }
    let u = unit(x).ok_or(Invalid("Invalid text baseline"))?;
    let cross = det(u, y);
    let (sx, sy) = (length(x), cross.abs());
    if !sy.is_finite() || sy == 0. {
        return Err(Invalid("Invalid transformed text height"));
    }
    let shear = u[0] * y[0] + u[1] * y[1];
    let shear = if shear.abs() <= 2. * f64::EPSILON * sy {
        0.
    } else {
        shear
    };
    let box_slant = value("BOX_SLANT_ANGLE").unwrap_or(0.);
    let slant = (shear + sx * box_slant.tan()).atan2(sy);
    let extent = extended
        .and_then(|e| e.parameters.last()?.reference())
        .and_then(|i| doc.record(i, "PLANAR_EXTENT"))
        .and_then(|r| Some([r.number(1)? * sx, r.number(2)? * sy]));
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
    let path = literal
        .string(offset + 3)
        .unwrap_or("RIGHT")
        .to_ascii_lowercase();
    // Character spacing is a length in the writing direction.
    let advance_scale = if matches!(path.as_str(), "down" | "up") {
        sy
    } else {
        sx
    };
    let spacing = style_item
        .and_then(|e| e.record("TEXT_STYLE_WITH_SPACING"))
        .and_then(|r| r.parameters.last()?.number())
        .map(|n| n * advance_scale);
    if !matrix.is_finite()
        || !slant.is_finite()
        || !width_factor.is_finite()
        || width_factor <= 0.
        || extent.is_some_and(|p| !finite(p))
        || spacing.is_some_and(|v| !v.is_finite())
    {
        return Err(Invalid("Invalid transformed text"));
    }
    Ok(Text {
        name: name.unwrap_or_default().to_owned(),
        text: text.to_owned(),
        literal: (text != original).then(|| original.to_owned()),
        attribute,
        insert: matrix.origin(),
        height,
        width_factor,
        spacing,
        slant,
        box_slant,
        box_rotation: value("BOX_ROTATE_ANGLE").unwrap_or(0.),
        rotation: angle(x),
        alignment: literal
            .string(offset + 2)
            .unwrap_or("baseline left")
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .to_ascii_lowercase(),
        path,
        font: literal.id(offset + 4).and_then(|i| font(doc, i)),
        style_name: style_name.map(str::to_owned),
        extent,
        mirrored: cross < 0.,
        mirror_direction,
        transform: matrix,
    })
}
