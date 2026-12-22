use serde::Serialize;
use std::collections::{HashMap, HashSet};

use crate::{Document, Record, Value};

#[derive(Default, Clone, Debug, Serialize)]
pub struct Style {
    pub color: Option<String>,
    pub line_type: Option<String>,
    pub line_width: Option<f64>,
    /// Positive visible lengths, negative gaps.
    pub dashes: Vec<f64>,
    pub text_style_id: Option<u64>,
    pub fill_pattern: Option<String>,
    pub hatch_ids: Vec<u64>,
    pub by_layer: Vec<String>,
}

#[derive(Debug, Serialize)]
pub struct Layer {
    pub id: u64,
    pub name: String,
    pub visible: bool,
    pub blocked: bool,
    pub on_in_all_views: bool,
    pub frozen_in: Vec<u64>,
    pub style: Style,
}

#[derive(Default)]
pub(super) struct Layers {
    pub all: Vec<Layer>,
    by_item: HashMap<u64, usize>,
    by_name: HashMap<String, usize>,
    pub hidden: HashSet<u64>,
}

impl Layers {
    pub fn new(doc: &Document) -> Self {
        let mut layers = Self::default();
        let props: HashMap<_, _> = doc
            .instances_of("LAYER_PROPERTIES")
            .filter_map(|(i, r)| Some((r.id(3)?, (i, r))))
            .collect();
        let styles: HashMap<_, _> = doc
            .instances_of("LAYER_STYLE_ASSIGNMENT")
            .filter_map(|(_, r)| Some((r.id(0)?, r)))
            .collect();
        for (id, assignment) in doc.instances_of("PRESENTATION_LAYER_ASSIGNMENT") {
            let n = layers.all.len();
            let name = assignment.string(0).unwrap_or("0").to_owned();
            let mut style = Style::default();
            let properties = props.get(&id).map(|&(i, r)| {
                if let Some(s) = styles.get(&i) {
                    for sty in s.ids(1) {
                        style.read(doc, sty);
                    }
                }
                r
            });
            let flag = |index, default| {
                properties
                    .and_then(|p| p.string(index))
                    .map_or(default, |v| v == "T")
            };
            let frozen_in = properties.into_iter().flat_map(|p| p.ids(1)).collect();
            layers.by_name.entry(name.clone()).or_insert(n);
            for item in assignment.ids(2) {
                layers.by_item.entry(item).or_insert(n);
            }
            layers.all.push(Layer {
                id,
                name,
                visible: flag(4, true),
                blocked: flag(0, false),
                on_in_all_views: flag(5, true),
                frozen_in,
                style,
            });
        }
        for (_, invisible) in doc.instances_of("INVISIBILITY") {
            layers.hidden.extend(invisible.ids(0));
        }
        for layer in &mut layers.all {
            layer.visible &= !layers.hidden.contains(&layer.id);
        }
        layers
    }
    pub fn find(&self, item: u64, target: u64, name: &str) -> Option<&Layer> {
        let idx = self
            .by_item
            .get(&item)
            .or_else(|| self.by_item.get(&target))
            .or_else(|| self.by_name.get(name))?;
        Some(&self.all[*idx])
    }
}

fn color(doc: &Document, id: u64) -> Option<String> {
    if let Some(rgb) = doc.record(id, "COLOUR_RGB") {
        if let Some(name) = rgb
            .string(0)
            .filter(|s| s.eq_ignore_ascii_case("byblock") || s.eq_ignore_ascii_case("bylayer"))
        {
            return Some(name.to_ascii_lowercase());
        }
        let channel = |v: f64| (v.clamp(0., 1.) * 255.).round() as u8;
        return Some(format!(
            "#{:02x}{:02x}{:02x}",
            channel(rgb.number(1)?),
            channel(rgb.number(2)?),
            channel(rgb.number(3)?)
        ));
    }
    doc.record(id, "PRE_DEFINED_COLOUR")?
        .string(0)
        .map(str::to_ascii_lowercase)
}

/// KOSDIC 1.2 Polyline, fields 5 and 6. Each assignment can carry
/// two named curve styles for one edge, including a bulged edge of a
/// composite curve. Resolve by numeric suffix, not by SET iteration order.
pub(super) fn segment_widths(doc: &Document, ids: &[u64]) -> Option<Vec<[f64; 2]>> {
    let mut widths = Vec::new();
    for &id in ids {
        let assignment = doc.record(id, "PRESENTATION_STYLE_ASSIGNMENT")?;
        for sty in assignment.ids(0) {
            let Some(r) = doc.record(sty, "CURVE_STYLE") else {
                continue;
            };
            let name = r.string(0)?.trim();
            let (prefix, index) = name.rsplit_once(' ')?;
            if !prefix.eq_ignore_ascii_case("curve style") {
                return None;
            }
            let width = r.number(2)?;
            if width < 0. {
                // -1 is an inherited pen, not a geometric width.
                return None;
            }
            widths.push((index.parse::<usize>().ok()?, width));
        }
    }
    if widths.is_empty() || !widths.len().is_multiple_of(2) {
        return None;
    }
    widths.sort_unstable_by_key(|&(index, _)| index);
    if widths.iter().enumerate().any(|(i, &(key, _))| key != i + 1) {
        return None;
    }
    Some(widths.chunks_exact(2).map(|w| [w[0].1, w[1].1]).collect())
}

impl Style {
    fn curve_style(&mut self, doc: &Document, r: &Record) {
        self.line_width = r.number(2);
        self.color = r.id(3).and_then(|id| color(doc, id));
        self.dashes.clear();
        self.line_type = None;
        if let Some(font) = r.id(1) {
            if let Some(pattern) = doc.record(font, "CURVE_STYLE_FONT") {
                self.line_type = pattern.string(0).map(str::to_owned);
                for part in pattern.ids(1) {
                    if let Some(segment) = doc.record(part, "CURVE_STYLE_FONT_PATTERN") {
                        if let (Some(on), Some(off)) = (segment.number(0), segment.number(1)) {
                            self.dashes.extend([on, -off]);
                        }
                    }
                }
            } else {
                self.line_type = doc
                    .record(font, "PRE_DEFINED_CURVE_FONT")
                    .and_then(|r| r.string(0))
                    .map(str::to_owned);
            }
        }
    }

    fn read(&mut self, doc: &Document, id: u64) {
        if let Some(curve) = doc.record(id, "CURVE_STYLE") {
            self.curve_style(doc, curve);
        } else if let Some(layer) = doc.record(id, "STYLE_ASSIGNMENT_BY_LAYER") {
            self.by_layer.extend(
                layer
                    .list(0)
                    .unwrap_or_default()
                    .iter()
                    .filter_map(Value::text)
                    .map(str::to_owned),
            );
        } else if let Some(text) = doc.entity(id).and_then(super::text::style_record) {
            self.text_style_id = Some(id);
            self.color = text
                .id(1)
                .and_then(|i| doc.record(i, "TEXT_STYLE_FOR_DEFINED_FONT"))
                .and_then(|r| r.id(0))
                .and_then(|i| color(doc, i));
        } else if let Some(fill) = doc.record(id, "FILL_AREA_STYLE") {
            for child in fill.ids(1) {
                if let Some(solid) = doc.record(child, "FILL_AREA_STYLE_COLOUR") {
                    self.color = solid.id(1).and_then(|i| color(doc, i));
                } else if let Some(hatch) = doc.record(child, "FILL_AREA_STYLE_HATCHING") {
                    self.hatch_ids.push(child);
                    self.fill_pattern = Some(
                        fill.string(0)
                            .filter(|v| !v.is_empty())
                            .unwrap_or("HATCH")
                            .to_owned(),
                    );
                    if let Some(r) = hatch.id(1).and_then(|i| doc.record(i, "CURVE_STYLE")) {
                        self.curve_style(doc, r);
                    }
                } else {
                    self.fill_pattern = Some("EXTERNAL".to_owned());
                }
            }
        } else if let Some(symbol) = doc.record(id, "SYMBOL_STYLE") {
            self.color = symbol
                .id(1)
                .and_then(|i| doc.record(i, "SYMBOL_COLOUR"))
                .and_then(|r| r.id(0))
                .and_then(|i| color(doc, i));
        }
    }

    pub(super) fn resolve(
        doc: &Document,
        ids: &[u64],
        layer: Option<&Layer>,
        parent: &Style,
    ) -> Style {
        let mut s = Style::default();
        for &id in ids {
            if let Some(assignment) = doc.record(id, "PRESENTATION_STYLE_ASSIGNMENT") {
                for sty in assignment.ids(0) {
                    s.read(doc, sty);
                }
            } else {
                s.read(doc, id);
            }
        }
        let by_layer = |key: &str| s.by_layer.iter().any(|n| n == key);
        let layer = layer.map(|l| &l.style);
        if by_layer("LINE_COLOUR")
            || by_layer("FILL_AREA")
            || matches!(s.color.as_deref(), None | Some("bylayer"))
        {
            s.color = layer.and_then(|l| l.color.clone()).or(s.color);
        } else if s.color.as_deref() == Some("byblock") {
            s.color = parent.color.clone().or(s.color);
        }
        if by_layer("LINE_THICKNESS") || s.line_width.is_none_or(|v| v < 0.) {
            s.line_width = layer.and_then(|l| l.line_width).or(s.line_width);
        }
        let inherit = if by_layer("LINE_STYLE") || s.line_type.is_none() {
            layer
        } else if s
            .line_type
            .as_deref()
            .is_some_and(|name| name.eq_ignore_ascii_case("byblock"))
        {
            Some(parent)
        } else {
            None
        };
        if let Some(other) = inherit.filter(|other| other.line_type.is_some()) {
            s.line_type = other.line_type.clone();
            s.dashes = other.dashes.clone();
        }
        s
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct HatchLine {
    pub id: u64,
    pub angle: f64,
    pub origin: super::Point,
    pub base: super::Point,
    pub offset: super::Point,
    pub dashes: Vec<f64>,
    pub color: Option<String>,
    pub width: Option<f64>,
}

impl HatchLine {
    pub(super) fn from_style(doc: &Document, id: u64, transform: super::Transform) -> Option<Self> {
        use super::math::*;
        let r = doc.record(id, "FILL_AREA_STYLE_HATCHING")?;
        let repeat = doc.record(r.id(2)?, "ONE_DIRECTION_REPEAT_FACTOR")?;
        let vector = doc.record(repeat.id(1)?, "VECTOR")?;
        let delta = mul(doc.direction(vector.id(1)?)?, vector.number(2)?);
        let offset = transform.vector(delta);
        let theta = r.number(5)?;
        let along = transform.vector([theta.cos(), theta.sin()]);
        let size = length(along);
        if !finite(offset)
            || !size.is_finite()
            || size == 0.
            || det(unit(along)?, offset).abs() <= length(offset) * 1e-12
        {
            return None;
        }
        let mut style = Style::default();
        style.curve_style(doc, doc.record(r.id(1)?, "CURVE_STYLE")?);
        let origin = transform.point(doc.point(r.id(3)?)?);
        let base = transform.point(doc.point(r.id(4)?)?);
        if !finite(origin) || !finite(base) {
            return None;
        }
        let dashes = style
            .dashes
            .into_iter()
            .map(|v| v * size)
            .collect::<Vec<_>>();
        if !dashes.iter().all(|v| v.is_finite()) {
            return None;
        }
        Some(Self {
            id,
            angle: angle(along),
            origin,
            base,
            offset,
            dashes,
            color: style.color,
            width: style.line_width,
        })
    }
}
