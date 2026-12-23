//! Resolve presentation relationships into placed primitives.
//!
//! Coordinates are in the source model's length unit. Arc and text angles
//! are in radians. Definitions and placement paths are retained alongside
//! the expanded geometry.
mod annotations;
mod clip;
mod curves;
mod fill;
mod math;
mod paper;
mod scene;
mod style;
mod text;

use crate::{Diagnostic, Document, Result};
pub use annotations::{AnnotationPart, Callout, Measurement};
pub use math::{Point, Transform};
use serde::Serialize;
pub use style::{HatchLine, Layer, Style};
pub use text::{Text, TextAttribute};

#[derive(Default, Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Space {
    #[default]
    Model,
    Paper,
}

/// Representation of numbered polyline widths on a flattened sheet.
#[derive(Default, Clone, Copy, Debug, PartialEq, Eq)]
pub enum StrokeMode {
    /// Trim the centreline and interpolate widths at the new endpoints.
    #[default]
    Centerline,
    /// Retain the complete pen behind a spatial filter where necessary.
    Mask,
    /// Convert solid wide strokes to filled, clipped paper contours.
    Outline,
}

#[derive(Default, Clone, Copy, Debug)]
pub struct DrawingOptions {
    /// Paper space applies the sheet origin and each camera placement.
    pub space: Space,
    /// Suppress camera masks in paper space. Model coordinates are never clipped.
    pub no_clip: bool,
    /// Emit paper transforms in mm for CAD layouts. In the model pass,
    /// defer per-view layer freezing to native viewports.
    pub layout: bool,
    /// Optional maximum sagitta in paper units for curved clipping paths.
    pub clip_tolerance: Option<f64>,
    pub stroke_mode: StrokeMode,
    pub sheet_id: Option<u64>,
    pub view_id: Option<u64>,
    pub include_hidden: bool,
    /// Preserve model-local coordinates for consumers that write block definitions.
    pub local_coordinates: bool,
}

#[derive(Debug, Serialize)]
pub struct Drawing {
    pub space: Space,
    /// Original items trimmed or discarded by the camera.
    pub clipped_count: usize,
    pub outside_count: usize,
    pub sheets: Vec<Sheet>,
    pub views: Vec<View>,
    pub definitions: Vec<Model>,
    pub placements: Vec<Placement>,
    pub layers: Vec<Layer>,
    pub entities: Vec<Item>,
    pub callouts: Vec<Callout>,
    pub diagnostics: Vec<Diagnostic>,
    /// Redundant closing segments and overlapping fill boundaries suppressed in placed geometry.
    pub normalized_closures: usize,
    pub hidden_count: usize,
    pub skipped_count: usize,
}

#[derive(Debug, Serialize)]
pub struct Sheet {
    pub id: u64,
    pub name: String,
    pub size: Option<Point>,
    pub frame: Option<Transform>,
    pub unit: Option<&'static str>,
    pub number: Option<String>,
    pub revision: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct View {
    pub sheet_id: u64,
    pub id: u64,
    pub image_id: u64,
    pub model_id: u64,
    pub camera_id: u64,
    pub mapping_id: u64,
    pub name: String,
    pub visible: bool,
    pub window_clip: bool,
    /// The four corners of the camera image in normalized paper coordinates.
    pub window: Option<[Point; 4]>,
    pub clip_id: Option<u64>,
    /// Exact shape in normalized paper coordinates, empty for a rectangular view.
    pub boundary: Vec<Segment>,
    pub clip_valid: bool,
    /// Effective loops computed when exporting native viewports.
    pub aperture: Option<Vec<Vec<Segment>>>,
    /// True for the zero-direction, shared frame encoding used by KOSCAD.
    pub shared_frame: bool,
    pub model_to_paper: Option<Transform>,
}

#[derive(Debug, Serialize)]
pub struct Model {
    pub id: u64,
    pub name: String,
    pub item_ids: Vec<u64>,
    pub unit: Option<&'static str>,
}

#[derive(Debug, Serialize)]
pub struct Placement {
    pub id: u64,
    pub definition_id: u64,
    pub map_id: u64,
    pub target_id: u64,
    pub source: Source,
    pub style: Style,
    pub local: Transform,
    pub transform: Transform,
}

#[derive(Clone, Debug, Serialize)]
pub struct Source {
    /// Position in the stream of drawing items, before splitting composites.
    pub order: usize,
    /// Index into the placement array for this particular occurrence.
    pub parent_placement: Option<usize>,
    pub sheet_id: Option<u64>,
    pub view_id: Option<u64>,
    /// Distinguishes multiple images and placements of the same view.
    pub view_index: Option<usize>,
    pub model_id: Option<u64>,
    pub placement_path: Vec<u64>,
    pub item_id: u64,
    pub target_id: u64,
    pub entity_id: u64,
    pub layer: String,
    pub visible: bool,
    pub style_ids: Vec<u64>,
    /// Ordered (start, end) widths in source units, before insertion or
    /// camera scaling. A clipped edge interpolates both of its new ends.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub segment_widths: Vec<[f64; 2]>,
    pub callout_id: Option<u64>,
    pub callout_order: Option<usize>,
    pub role: Option<&'static str>,
    /// The closed terminator hides any linework drawn behind it.
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub blanked: bool,
    /// Visible aperture for a partially clipped label in sheet coordinates.
    /// Each polygon is an exterior ring without a repeated closing vertex.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub text_clip: Vec<Vec<Point>>,
    /// As for text_clip, the visible aperture of a wide polyline.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub stroke_clip: Vec<Vec<Point>>,
    pub approximation: Option<&'static str>,
}

#[derive(Debug, Serialize)]
pub struct Item {
    pub source: Source,
    pub style: Style,
    pub geometry: Geometry,
}

#[derive(Clone, Debug, Serialize)]
pub struct Segment {
    pub id: u64,
    pub geometry: Geometry,
}

#[derive(Clone, Debug, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Geometry {
    Line {
        start: Point,
        end: Point,
    },
    Polyline {
        points: Vec<Point>,
        closed: bool,
    },
    Circle {
        center: Point,
        radius: f64,
    },
    Arc {
        center: Point,
        radius: f64,
        start_angle: f64,
        sweep: f64,
    },
    /// General affine image of a conic, p(t) = center + axis_x*cos(t) + axis_y*sin(t).
    Ellipse {
        center: Point,
        axis_x: Point,
        axis_y: Point,
        start_param: f64,
        sweep: f64,
    },
    Bezier {
        degree: usize,
        control_points: Vec<Point>,
    },
    Text(Box<Text>),
    Point {
        position: Point,
    },
    Fill {
        loops: Vec<Vec<Segment>>,
        closed: bool,
        reordered_loops: usize,
        pattern: Option<String>,
        pattern_lines: Vec<HatchLine>,
    },
}

#[derive(Debug)]
pub(super) enum Problem {
    Invalid(&'static str),
    Unsupported(&'static str),
    Cycle,
    Limit,
}
type ShapeResult<T> = std::result::Result<T, Problem>;

const MAX_DEPTH: usize = 48;
// Clipping one edge against a rectangular camera window costs about fifteen
// units. This leaves room for about two million edges, twice the number of
// instances that the reader accepts.
const MAX_WORK: usize = 30_000_000;
const MAX_EMITTED: usize = crate::MAX_ENTITIES;
#[derive(Default)]
struct Budget {
    work: usize,
    emitted: usize,
    closures: usize,
}
impl Budget {
    fn charge(&mut self, n: usize) -> ShapeResult<()> {
        self.work = self.work.checked_add(n).ok_or(Problem::Limit)?;
        if self.work > MAX_WORK {
            return Err(Problem::Limit);
        }
        Ok(())
    }
    fn emit(&mut self) -> ShapeResult<()> {
        self.emitted += 1;
        if self.emitted > MAX_EMITTED {
            return Err(Problem::Limit);
        }
        Ok(())
    }
}

impl Document {
    pub fn to_drawing(&self, options: DrawingOptions) -> Result<Drawing> {
        if options.stroke_mode == StrokeMode::Outline && options.space != Space::Paper {
            return Err(crate::Error::Data(
                "Stroke outlines require paper space".into(),
            ));
        }
        if options.local_coordinates && options.space == Space::Paper {
            return Err(crate::Error::Data(
                "Block-local coordinates cannot be used in paper space".into(),
            ));
        }
        if options
            .clip_tolerance
            .is_some_and(|v| v <= 0. || !v.is_finite())
        {
            return Err(crate::Error::Data(
                "clip_tolerance must be positive and finite".into(),
            ));
        }
        scene::build(self, options, false)
    }

    /// Resolve the labels displayed by KOSDIC Viewer 1.3.001. The renderer
    /// applies the camera masks to the resulting uncut paper geometry.
    /// Use `to_drawing` for attribute values used in CAD export.
    pub fn to_viewer_drawing(
        &self,
        sheet_id: Option<u64>,
        view_id: Option<u64>,
    ) -> Result<Drawing> {
        let options = DrawingOptions {
            sheet_id,
            view_id,
            space: Space::Paper,
            no_clip: true,
            ..DrawingOptions::default()
        };
        scene::build(self, options, true)
    }
}
