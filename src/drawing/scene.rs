use super::annotations;
use super::curves::Curves;
use super::math::*;
use super::style::Layers;
use super::{
    text, Budget, Drawing, DrawingOptions, Geometry, Item, Model, Placement, Problem, ShapeResult,
    Sheet, Source, Space, Style, View, MAX_DEPTH,
};
use crate::{Diagnostic, Document, Error, Record, Result, Value};
use std::collections::HashSet;
use Problem::{Invalid, Unsupported};

#[derive(Clone)]
struct AnnotationContext {
    id: u64,
    order: usize,
    layer: String,
    role: &'static str,
    blanked: bool,
    approximation: Option<&'static str>,
    split_flags: Option<[bool; 2]>,
}

#[derive(Clone)]
struct Context<'a> {
    attributes: Option<&'a text::AttributeValues<'a>>,
    annotation: Option<AnnotationContext>,
    sheet: Option<u64>,
    view: Option<u64>,
    view_index: Option<usize>,
    model: Option<u64>,
    path: Vec<u64>,
    placement: Option<usize>,
    transform: Transform,
    visible: bool,
    style: Style,
}
impl Context<'_> {
    fn root(sheet: Option<u64>, view: Option<u64>, model: Option<u64>) -> Self {
        Self {
            annotation: None,
            attributes: None,
            sheet,
            view,
            view_index: None,
            model,
            path: vec![],
            placement: None,
            transform: Transform::IDENTITY,
            visible: true,
            style: Style::default(),
        }
    }
}

struct Builder<'a> {
    doc: &'a Document,
    layers: Layers,
    options: DrawingOptions,
    viewer: bool,
    drawing: Drawing,
    budget: Budget,
    active: HashSet<u64>,
    checked: HashSet<u64>,
}

fn unit(doc: &Document, model: &Record) -> Option<&'static str> {
    let units = doc.record(model.id(2)?, "GLOBAL_UNIT_ASSIGNED_CONTEXT")?;
    for unit in units.ids(0) {
        if doc.record(unit, "LENGTH_UNIT").is_none() {
            continue;
        }
        let si = doc.record(unit, "SI_UNIT")?;
        if si.string(1) != Some("METRE") {
            return None;
        }
        return match si.parameters.first()? {
            Value::Unset => Some("m"),
            Value::Enumeration(p) => match p.as_str() {
                "MILLI" => Some("mm"),
                "CENTI" => Some("cm"),
                "KILO" => Some("km"),
                "MICRO" => Some("um"),
                _ => None,
            },
            _ => None,
        };
    }
    None
}

fn millimetres(unit: Option<&str>) -> f64 {
    match unit {
        Some("km") => 1e6,
        Some("m") => 1e3,
        Some("cm") => 10.,
        Some("um") => 0.001,
        _ => 1.,
    }
}

fn named<'a>(doc: &'a Document, id: u64, r: &'a Record) -> &'a str {
    r.string(0)
        .or_else(|| {
            doc.record(id, "REPRESENTATION_ITEM")
                .and_then(|r| r.string(0))
        })
        .unwrap_or("")
}

pub(super) fn mapped(r: &Record) -> Option<(u64, u64)> {
    let [.., source, target] = r.parameters.as_slice() else {
        return None;
    };
    Some((source.reference()?, target.reference()?))
}

const REPRESENTATIONS: [&str; 5] = [
    "DRAUGHTING_MODEL",
    "DRAUGHTING_SYMBOL_REPRESENTATION",
    "DRAWING_SHEET_LAYOUT",
    "DRAUGHTING_SUBFIGURE_REPRESENTATION",
    "SYMBOL_REPRESENTATION",
];

fn definition(doc: &Document, id: u64) -> Option<&Record> {
    REPRESENTATIONS
        .iter()
        .find_map(|name| doc.record(id, name).filter(|r| r.list(1).is_some()))
}

pub(super) fn build(doc: &Document, options: DrawingOptions, viewer: bool) -> Result<Drawing> {
    let mut seen = HashSet::new();
    let definitions = REPRESENTATIONS
        .into_iter()
        .flat_map(|name| doc.instances_of(name))
        .filter(|(id, r)| r.list(1).is_some() && seen.insert(*id))
        .map(|(id, r)| Model {
            id,
            name: r.string(0).unwrap_or_default().to_owned(),
            item_ids: r.ids(1).collect(),
            unit: unit(doc, r),
        })
        .collect();
    let drawing = Drawing {
        space: options.space,
        clipped_count: 0,
        outside_count: 0,
        sheets: vec![],
        views: vec![],
        definitions,
        placements: vec![],
        layers: vec![],
        entities: vec![],
        callouts: vec![],
        diagnostics: vec![],
        normalized_closures: 0,
        hidden_count: 0,
        skipped_count: 0,
    };
    let mut builder = Builder {
        doc,
        layers: Layers::new(doc),
        options,
        viewer,
        drawing,
        budget: Budget::default(),
        active: HashSet::new(),
        checked: HashSet::new(),
    };
    builder
        .roots()
        .map_err(|_| Error::Limit("drawing expansion, nesting or diagnostics"))?;
    if options.sheet_id.is_some() && builder.drawing.sheets.is_empty() {
        return Err(Error::Data("requested sheet not found".into()));
    }
    if options.view_id.is_some() && builder.drawing.views.is_empty() {
        return Err(Error::Data("requested view not found in selection".into()));
    }
    if options.space == Space::Paper {
        if builder.drawing.sheets.is_empty() {
            return Err(Error::Data("Paper space requires a drawing sheet".into()));
        }
        if options.stroke_mode == super::StrokeMode::Outline {
            super::clip::outline_strokes(
                &mut builder.drawing,
                &mut builder.budget,
                options.clip_tolerance,
            )
            .map_err(|_| Error::Limit("stroke outline work or output geometry"))?;
        }
        if !options.no_clip {
            super::clip::apply(
                &mut builder.drawing,
                &mut builder.budget,
                options.clip_tolerance,
                options.stroke_mode != super::StrokeMode::Centerline,
            )
            .map_err(|_| Error::Limit("clipping work or output geometry"))?;
        }
    }
    builder.drawing.normalized_closures = builder.budget.closures;
    builder.drawing.layers = builder.layers.all;
    Ok(builder.drawing)
}

impl Builder<'_> {
    fn warn(&mut self, code: &'static str, id: Option<u64>, message: &str) -> ShapeResult<()> {
        if self.drawing.diagnostics.len() >= crate::MAX_DIAGNOSTICS {
            return Err(Problem::Limit);
        }
        self.drawing
            .diagnostics
            .push(Diagnostic::new(code, message, id));
        Ok(())
    }
    fn failed(&mut self, id: u64, problem: Problem) -> ShapeResult<()> {
        let (code, msg) = match problem {
            Invalid(m) => ("invalid-geometry", m),
            Unsupported(m) => ("unsupported-item", m),
            Problem::Cycle => (
                "cyclic-reference",
                "Cycle on the current placement, curve or text path",
            ),
            Problem::Limit => return Err(Problem::Limit),
        };
        self.drawing.skipped_count += 1;
        self.warn(code, Some(id), msg)
    }
    fn roots(&mut self) -> ShapeResult<()> {
        let doc = self.doc;
        let sizes: std::collections::HashMap<_, _> = doc
            .instances_of("PRESENTATION_SIZE")
            .filter_map(|(_, r)| Some((r.id(0)?, doc.planar_box(r.id(1)?)?)))
            .collect();
        let numbers: std::collections::HashMap<_, _> = doc
            .instances_of("DRAWING_SHEET_REVISION_USAGE")
            .filter_map(|(_, r)| Some((r.id(0)?, r.string(2)?)))
            .collect();
        let mapped_view = |item| {
            doc.record(item, "MAPPED_ITEM")
                .and_then(mapped)
                .and_then(|(source, _)| doc.record(source, "CAMERA_USAGE"))
                .and_then(|cam| cam.id(1))
        };
        let mut has_sheet = false;
        for (id, sheet) in doc.instances_of("DRAWING_SHEET_REVISION") {
            has_sheet = true;
            if self
                .options
                .sheet_id
                .is_some_and(|requested| requested != id)
            {
                continue;
            }
            // A view may be placed on more than one sheet. Keep all of
            // its sheets, but do not emit unrelated empty layout tabs.
            if self.options.sheet_id.is_none()
                && self.options.view_id.is_some_and(|selected| {
                    !sheet.ids(1).any(|item| mapped_view(item) == Some(selected))
                })
            {
                continue;
            }
            let (size, frame) = sizes.get(&id).copied().unzip();
            let mut context = Context::root(Some(id), None, None);
            if self.options.space == Space::Paper {
                if size.is_some_and(|s| s.iter().any(|&a| a < 0.)) {
                    self.warn(
                        "invalid-sheet-size",
                        Some(id),
                        "Negative sheet extent. Ignoring the invalid paper origin",
                    )?;
                } else if let Some(t) = frame.and_then(Transform::inverse) {
                    context.transform = t;
                } else {
                    self.warn(
                        "missing-sheet-frame",
                        Some(id),
                        "Missing sheet size or axis. Using the sheet coordinate system",
                    )?;
                }
            }
            if self.options.layout && self.options.space == Space::Paper {
                let scale = millimetres(unit(doc, sheet));
                context.transform = context
                    .transform
                    .then(Transform::IDENTITY.scale(scale, scale));
            }
            self.drawing.sheets.push(Sheet {
                id,
                name: sheet.string(0).unwrap_or("").to_owned(),
                size,
                frame,
                unit: unit(doc, sheet),
                number: numbers
                    .get(&id)
                    .filter(|s| !s.is_empty())
                    .map(|s| s.to_string()),
                revision: sheet
                    .string(3)
                    .filter(|s| !s.is_empty())
                    .map(str::to_string),
            });
            context.visible = !self.layers.hidden.contains(&id);
            for item in sheet.ids(1) {
                if let Some(view) = mapped_view(item) {
                    if self
                        .options
                        .view_id
                        .is_some_and(|selected| selected != view)
                    {
                        continue;
                    }
                    let Some(presentation) = doc.record(view, "PRESENTATION_VIEW") else {
                        self.failed(item, Invalid("Missing presentation view"))?;
                        continue;
                    };
                    let mut overlay = context.clone();
                    overlay.view = Some(view);
                    overlay.visible &= ![item, view]
                        .iter()
                        .any(|id| self.layers.hidden.contains(id));
                    for entry in presentation.ids(1) {
                        if doc.record(entry, "CAMERA_IMAGE_2D_WITH_SCALE").is_some()
                            || doc.record(entry, "CAMERA_IMAGE").is_some()
                        {
                            if let Err(e) = self.view(item, view, entry, presentation) {
                                self.failed(entry, e)?;
                            }
                        } else if self.options.space == Space::Paper
                            || self.options.layout
                            || self.options.view_id.is_none()
                        {
                            // View annotations belong to the presentation, outside
                            // the model camera. Apply the view placement only.
                            if self.options.space == Space::Paper {
                                let Some(local) = super::paper::view_placement(doc, item) else {
                                    self.failed(
                                        entry,
                                        Invalid("Invalid view annotation placement"),
                                    )?;
                                    continue;
                                };
                                overlay.transform = local.then(context.transform);
                            }
                            if let Err(e) = self.item(entry, &overlay, 0) {
                                self.failed(entry, e)?;
                            }
                        }
                    }
                } else if self.options.view_id.is_none() {
                    // Paper-space annotations stay separate from model coordinates.
                    if let Err(e) = self.item(item, &context, 0) {
                        self.failed(item, e)?;
                    }
                }
            }
        }
        if !has_sheet && self.options.sheet_id.is_none() && self.options.view_id.is_none() {
            let definitions: HashSet<_> = doc
                .instances_of("REPRESENTATION_MAP")
                .filter_map(|(_, r)| r.id(1))
                .collect();
            self.warn(
                "missing-sheet",
                None,
                "No drawing sheet. Reading unplaced root models in model coordinates",
            )?;
            for (id, _) in doc.instances_of("DRAUGHTING_MODEL") {
                if !definitions.contains(&id) {
                    self.walk(&Context::root(None, None, Some(id)))?;
                }
            }
        }
        if self.drawing.entities.is_empty() {
            self.warn("empty-drawing", None, "No drawable items in the selection")?;
        }
        Ok(())
    }

    fn view(
        &mut self,
        mapping_id: u64,
        id: u64,
        image_id: u64,
        presentation: &Record,
    ) -> ShapeResult<()> {
        self.budget.charge(1)?;
        let doc = self.doc;
        let image = doc
            .record(image_id, "CAMERA_IMAGE_2D_WITH_SCALE")
            .or_else(|| doc.record(image_id, "CAMERA_IMAGE"))
            .ok_or(Unsupported("Unsupported view item"))?;
        let (source, target) = mapped(image)
            .or_else(|| doc.record(image_id, "MAPPED_ITEM").and_then(mapped))
            .ok_or(Invalid("Invalid view mapping"))?;
        let (camera_id, model_id) = doc
            .record(source, "CAMERA_USAGE")
            .and_then(mapped)
            .ok_or(Invalid("Missing model camera usage"))?;
        let camera = doc
            .record(camera_id, "CAMERA_MODEL_D2_SHAPE_CLIPPING")
            .or_else(|| doc.record(camera_id, "CAMERA_MODEL_D2"));
        let clip_id = camera.and_then(|r| r.id(3)).filter(|&cid| {
            !doc.record(cid, "COMPOSITE_CURVE")
                .and_then(|r| r.list(1))
                .is_some_and(|v| v.is_empty())
        });
        let sheet = self.drawing.sheets.last().ok_or(Invalid("Missing sheet"))?;
        let sheet_id = sheet.id;
        let size = sheet.size;
        let mut sheet_transform = sheet
            .frame
            .filter(|_| !sheet.size.is_some_and(|s| s.iter().any(|&a| a < 0.)))
            .and_then(Transform::inverse)
            .unwrap_or(Transform::IDENTITY);
        if self.options.layout {
            let scale = millimetres(sheet.unit);
            sheet_transform = sheet_transform.then(Transform::IDENTITY.scale(scale, scale));
        }
        let placement = camera.and_then(|r| {
            super::paper::placement(doc, sheet, mapping_id, r, target, sheet_transform)
        });
        let mut model_to_paper = placement.as_ref().and_then(|p| p.matrix);
        let window = placement.as_ref().and_then(|p| p.corners);
        let shared_frame = placement.is_some_and(|p| p.shared);
        let window_clip = camera.is_some_and(|r| r.string(2) == Some("T"));
        let mut clip_valid = true;
        let mut boundary = Vec::new();
        if let Some(cid) = clip_id {
            // KOSDIC drawing_sheet.Boundaries are in the sheet coordinate system.
            let result = Curves {
                doc,
                transform: sheet_transform,
                budget: &mut self.budget,
                partial: None,
            }
            .collect(cid);
            match result {
                Ok(mut curves) => {
                    clip_valid = super::curves::join_boundary(&mut curves).0
                        && super::clip::has_area(&curves);
                    if clip_valid {
                        boundary = curves;
                    }
                }
                Err(Problem::Limit) => return Err(Problem::Limit),
                _ => clip_valid = false,
            }
            if !clip_valid {
                self.warn(
                    "invalid-clip",
                    Some(cid),
                    "Missing, open or degenerate clipping boundary. The camera window is retained",
                )?;
            }
        }
        let paper = self.options.space == Space::Paper;
        if paper
            && shared_frame
            && model_to_paper.is_none()
            && camera.and_then(|r| r.id(1)) == Some(target)
            && size.is_some_and(|s| s.iter().any(|&a| a <= 0.))
        {
            // Equal camera and image boxes still identify a 1:1 placement.
            // There is no finite window to clip to in this case.
            model_to_paper = Some(sheet_transform);
            self.warn("degenerate-paper-size",Some(image_id),"Non-positive size on a shared camera box. Keeping geometry without rectangular clipping")?;
        } else if model_to_paper.is_none() {
            self.warn(
                "unknown-paper-transform",
                Some(image_id),
                if paper {
                    "Missing or degenerate camera or view placement. Cannot place this image"
                } else {
                    "Missing or degenerate camera or view placement. Model coordinates are retained"
                },
            )?;
        }
        let index = self.drawing.views.len();
        let visible = ![sheet_id, mapping_id, id, image_id, camera_id, model_id]
            .iter()
            .any(|id| self.layers.hidden.contains(id));
        self.drawing.views.push(View {
            sheet_id,
            id,
            image_id,
            model_id,
            camera_id,
            mapping_id,
            name: presentation.string(0).unwrap_or("").to_string(),
            visible,
            window_clip,
            window,
            clip_id,
            boundary,
            clip_valid,
            aperture: None,
            shared_frame,
            model_to_paper,
        });
        if self.options.layout
            && !paper
            && !self.options.no_clip
            && !self.drawing.views[index].boundary.is_empty()
        {
            let (loops, sampled) = super::clip::aperture(
                &self.drawing.views[index],
                &mut self.budget,
                self.options.clip_tolerance,
            )?;
            self.drawing.views[index].aperture = Some(loops);
            if sampled {
                self.warn(
                    "sampled-clip",
                    clip_id,
                    "Clipped viewport boundary sampled at the paper tolerance",
                )?;
            }
        }
        let mut context = Context::root(Some(sheet_id), Some(id), Some(model_id));
        context.view_index = Some(index);
        context.visible = visible;
        if paper {
            let Some(matrix) = model_to_paper else {
                self.drawing.skipped_count += 1;
                return Ok(());
            };
            context.transform = matrix;
        }
        self.walk(&context)
    }

    fn walk(&mut self, context: &Context<'_>) -> ShapeResult<()> {
        let model = context.model.ok_or(Invalid("Missing model id"))?;
        if self.active.contains(&model) {
            return Err(Problem::Cycle);
        }
        if self.active.len() >= MAX_DEPTH {
            return Err(Problem::Limit);
        }
        let record = definition(self.doc, model).ok_or(Invalid("Missing draughting model"))?;
        let items = record.list(1).ok_or(Invalid("Missing model items"))?;
        self.active.insert(model);
        self.budget.charge(items.len())?;
        if self.checked.insert(model) {
            self.check_model(model, record)?;
        }
        for (position, value) in items.iter().enumerate() {
            let Some(id) = value.reference() else {
                self.failed(model, Invalid("Invalid model item"))?;
                continue;
            };
            if let Err(e) = self.item(id, context, position) {
                self.failed(id, e)?;
            }
        }
        self.active.remove(&model);
        Ok(())
    }

    fn check_model(&mut self, id: u64, model: &Record) -> ShapeResult<()> {
        let doc = self.doc;
        if unit(doc, model).is_none() {
            self.warn(
                "unknown-length-unit",
                Some(id),
                "No supported length unit. Coordinates are unscaled",
            )?;
        }
        let angular = model
            .id(2)
            .and_then(|context| doc.record(context, "GLOBAL_UNIT_ASSIGNED_CONTEXT"))
            .and_then(|r| {
                r.ids(0)
                    .find(|&i| doc.record(i, "PLANE_ANGLE_UNIT").is_some())
            })
            .and_then(|i| doc.record(i, "SI_UNIT"));
        if !angular.is_some_and(|r| {
            matches!(r.parameters.first(), Some(Value::Unset)) && r.string(1) == Some("RADIAN")
        }) {
            self.warn(
                "assumed-radians",
                Some(id),
                "No supported angle unit. Angular parameters are interpreted as radians",
            )?;
        }

        // A shape set is a geometry index, independent of display style.
        // Report unpresented shapes without creating extra drawing items.
        let mut presented = HashSet::new();
        let mut shapes = Vec::new();
        for item in model.ids(1) {
            let target = doc
                .record(item, "STYLED_ITEM")
                .and_then(|r| r.parameters.last()?.reference())
                .unwrap_or(item);
            presented.insert(target);
            if let Some(shape) = doc
                .record(target, "MAPPED_ITEM")
                .and_then(mapped)
                .and_then(|(map, _)| doc.record(map, "REPRESENTATION_MAP"))
                .and_then(|r| doc.record(r.id(1)?, "SHAPE_REPRESENTATION"))
            {
                shapes.push(shape);
            }
        }
        for shape in shapes {
            for set in shape.ids(1) {
                self.budget.charge(1)?;
                if let Some(curves) = doc.record(set, "GEOMETRIC_CURVE_SET") {
                    for curve in curves.ids(1) {
                        self.budget.charge(1)?;
                        if !presented.contains(&curve) {
                            self.warn("unpresented-curve", Some(curve), "Curve is indexed by the shape set without a matching presentation item")?;
                        }
                    }
                }
            }
        }
        Ok(())
    }

    // KOSDIC 1.2 Multi_text_string. Each literal carries its own location,
    // direction, font and extent. The enclosing extent is not a line pitch.
    fn collected_text(
        &mut self,
        members: &[Value],
        source: &Source,
        style: &Style,
        transform: Transform,
    ) -> ShapeResult<()> {
        let id = source.entity_id;
        if members.is_empty() {
            return Err(Invalid("Missing composite text members"));
        }
        if self.active.len() >= MAX_DEPTH {
            return Err(Problem::Limit);
        }
        if !self.active.insert(id) {
            return Err(Problem::Cycle);
        }
        self.budget.charge(members.len())?;
        for value in members {
            let Some(child) = value.reference().and_then(|i| self.doc.entity(i)) else {
                self.failed(id, Invalid("Invalid composite text member"))?;
                continue;
            };
            let mut part = source.clone();
            part.entity_id = child.id;
            part.order = self.budget.emitted;
            if self.layers.hidden.contains(&child.id) {
                self.drawing.hidden_count += 1;
                if !self.options.include_hidden {
                    continue;
                }
                part.visible = false;
            }
            if let Some(nested) = text::collected(child) {
                if let Err(problem) = self.collected_text(nested, &part, style, transform) {
                    self.failed(child.id, problem)?;
                }
                continue;
            }
            self.budget.emit()?;
            match text::resolve(
                self.doc,
                child.id,
                transform,
                style,
                None,
                text::Label::Literal,
            ) {
                Ok(literal) => self.drawing.entities.push(Item {
                    source: part,
                    style: style.clone(),
                    geometry: Geometry::Text(Box::new(literal)),
                }),
                Err(problem) => self.failed(child.id, problem)?,
            }
        }
        self.active.remove(&id);
        Ok(())
    }

    fn item(&mut self, item_id: u64, context: &Context<'_>, position: usize) -> ShapeResult<()> {
        let doc = self.doc;
        let entity = doc.entity(item_id).ok_or(Invalid("Missing model item"))?;
        let (target_id, style_ids, name) =
            if let Some((styles, target)) = annotations::styled(entity) {
                self.budget.charge(styles.len())?;
                let ids = styles
                    .iter()
                    .filter_map(Value::reference)
                    .collect::<Vec<_>>();
                let name = entity
                    .record("STYLED_ITEM")
                    .or_else(|| entity.records.first())
                    .map_or("", |r| named(doc, item_id, r));
                (target, ids, name)
            } else if entity.record("STYLED_ITEM").is_some() {
                return Err(Invalid("Incomplete STYLED_ITEM"));
            } else if let Some(r) = annotations::record(entity) {
                (item_id, Vec::new(), named(doc, item_id, r))
            } else if entity.record("AXIS2_PLACEMENT_2D").is_some() {
                return Ok(());
            } else {
                (item_id, Vec::new(), "")
            };
        let target = doc
            .entity(target_id)
            .ok_or(Invalid("Missing drawing target"))?;
        let mapping = target
            .record("MAPPED_ITEM")
            .or_else(|| target.record("ANNOTATION_SYMBOL"))
            .and_then(mapped);
        let is_text = target.record("TEXT_LITERAL_WITH_EXTENT").is_some()
            || target.record("TEXT_LITERAL").is_some();
        if !is_text {
            // The shape set indexes geometry already reached via presentation
            // items. It is not another insertion of those same curves.
            if let Some((map_id, _)) = mapping {
                if let Some(rep) = doc
                    .record(map_id, "REPRESENTATION_MAP")
                    .and_then(|r| r.id(1))
                {
                    if doc.record(rep, "SHAPE_REPRESENTATION").is_some() {
                        return Ok(());
                    }
                }
            }
        }
        let layer_name = context
            .annotation
            .as_ref()
            .map(|part| part.layer.as_str())
            .or_else(|| name.split(';').next().filter(|s| !s.is_empty()))
            .unwrap_or("0");
        let layer = self.layers.find(item_id, target_id, layer_name);
        let attribute = if is_text {
            text::attribute(name, target)
        } else {
            None
        };
        // A hidden attribute still has a place in its insertion's value list.
        let label = text::label(
            attribute.as_ref(),
            context.attributes,
            self.viewer.then_some(position),
        );
        let visible = context.visible
            && attribute.as_ref().is_none_or(|a| a.visible)
            && !self.layers.hidden.contains(&item_id)
            && !self.layers.hidden.contains(&target_id)
            && layer.is_none_or(|l| {
                l.visible
                    && ((self.options.layout && self.options.space == Space::Model)
                        || !context.view.is_some_and(|v| l.frozen_in.contains(&v)))
            });
        if !visible {
            self.drawing.hidden_count += 1;
            if !self.options.include_hidden {
                return Ok(());
            }
        }
        let style = Style::resolve(doc, &style_ids, layer, &context.style);
        let mut source = Source {
            parent_placement: context.placement,
            order: self.budget.emitted,
            sheet_id: context.sheet,
            view_id: context.view,
            view_index: context.view_index,
            model_id: context.model,
            placement_path: context.path.clone(),
            item_id,
            target_id,
            entity_id: target_id,
            layer: layer
                .map(|l| l.name.as_str())
                .unwrap_or(layer_name)
                .to_owned(),
            visible,
            style_ids,
            segment_widths: Vec::new(),
            callout_id: context.annotation.as_ref().map(|p| p.id),
            callout_order: context.annotation.as_ref().map(|p| p.order),
            role: context.annotation.as_ref().map(|p| p.role),
            blanked: context.annotation.as_ref().is_some_and(|p| p.blanked),
            text_clip: Vec::new(),
            stroke_clip: Vec::new(),
            approximation: context.annotation.as_ref().and_then(|p| p.approximation),
        };
        let transform = if self.options.local_coordinates {
            Transform::IDENTITY
        } else {
            context.transform
        };
        if annotations::record(target).is_some() {
            if context.annotation.is_some() || self.active.contains(&target_id) {
                return Err(Problem::Cycle);
            }
            self.budget.emit()?;
            let group = annotations::resolve(doc, target, source, transform, &mut self.budget)?;
            let mut member_context = context.clone();
            member_context.style = style;
            let single_line = group
                .parts
                .iter()
                .filter(|p| p.role == "dimension_line")
                .count()
                == 1;
            for part in &group.parts {
                let blanked = doc.info.version.as_deref() != Some("1.1")
                    && matches!(
                        part.symbol.as_deref(),
                        Some("blanked arrow" | "blanked box" | "blanked dot")
                    );
                let approximation = match part.symbol.as_deref() {
                    Some("integral symbol") => {
                        Some("Integral terminator fitted with two tangent arcs")
                    }
                    _ if blanked => Some("Blanked terminator represented by its boundary"),
                    _ => None,
                };
                member_context.annotation = Some(AnnotationContext {
                    id: target_id,
                    order: group.source.order,
                    layer: group.source.layer.clone(),
                    role: part.role,
                    blanked,
                    approximation,
                    split_flags: if part.role == "dimension_line"
                        && part.flags.len() == 2
                        && part.flags[0] != part.flags[1]
                        && single_line
                    {
                        Some([part.flags[0], part.flags[1]])
                    } else {
                        None
                    },
                });
                member_context.visible = visible && part.enabled;
                if let Err(problem) = self.item(part.id, &member_context, position) {
                    self.failed(part.id, problem)?;
                }
            }
            self.drawing.callouts.push(group);
            return Ok(());
        }
        if let Some(members) = text::collected(target) {
            return self.collected_text(members, &source, &style, transform);
        }
        let geometry = if is_text {
            self.budget.emit()?;
            Geometry::Text(Box::new(text::resolve(
                doc, target_id, transform, &style, attribute, label,
            )?))
        } else if let Some((map_id, location)) = mapping {
            let (origin, definition_id) = doc
                .record(map_id, "REPRESENTATION_MAP")
                .or_else(|| doc.record(map_id, "SYMBOL_REPRESENTATION_MAP"))
                .and_then(mapped)
                .ok_or(Invalid("Missing representation map"))?;
            let local = doc
                .symbol_transform(origin, location)
                .ok_or(Invalid("Invalid or singular symbol placement"))?;
            let matrix = local.then(context.transform);
            if !matrix.is_finite() {
                return Err(Invalid("Placement overflow"));
            }
            if self.active.contains(&definition_id) {
                return Err(Problem::Cycle);
            }
            if definition(doc, definition_id).is_none() {
                return Err(Unsupported("Unsupported symbol representation"));
            }
            self.budget.emit()?;
            let mut path = context.path.clone();
            path.push(target_id);
            self.drawing.placements.push(Placement {
                id: target_id,
                definition_id,
                map_id,
                target_id: location,
                source,
                style: style.clone(),
                local,
                transform: matrix,
            });
            // Resolve values per insertion. Nested symbols get their own
            // bindings, even when their tag names coincide with a parent's.
            let attributes = if name.rsplit_once(';').is_some_and(|(_, marker)| {
                marker.eq_ignore_ascii_case("Attribute_subfigure_locate")
            }) {
                let raw = target
                    .record("MAPPED_ITEM")
                    .map_or("", |r| named(doc, target_id, r));
                self.budget.charge(raw.len())?;
                Some(text::attribute_values(raw, self.viewer))
            } else {
                None
            };
            let next = Context {
                attributes: attributes.as_ref(),
                annotation: context.annotation.clone(),
                sheet: context.sheet,
                view: context.view,
                view_index: context.view_index,
                model: Some(definition_id),
                placement: Some(self.drawing.placements.len() - 1),
                path,
                transform: matrix,
                visible,
                style,
            };
            return self.walk(&next);
        } else if let Some(fill) = target.record("ANNOTATION_FILL_AREA") {
            let pattern_lines = style
                .hatch_ids
                .iter()
                .map(|&id| super::HatchLine::from_style(doc, id, transform))
                .collect::<Option<Vec<_>>>();
            if pattern_lines.is_none() {
                self.warn(
                    "invalid-hatch",
                    Some(target_id),
                    "Incomplete hatch pattern. Keeping only the boundaries",
                )?;
            }
            self.budget.emit()?;
            let boundaries = super::fill::boundaries(
                doc,
                fill,
                transform,
                pattern_lines
                    .as_ref()
                    .is_some_and(|lines| !lines.is_empty()),
                &mut self.budget,
            )?;
            if boundaries.trimmed {
                self.warn(
                    "trimmed-hatch",
                    Some(target_id),
                    "Hatch edges trimmed to a single cycle on the source curves",
                )?;
            }
            if boundaries.fitted {
                let note = "Continuous spline ends joined within one part per million of the control bounds";
                source.approximation = Some(note);
                self.warn("joined-spline-fill", Some(target_id), note)?;
            }
            if !boundaries.closed {
                self.warn(
                    "open-fill",
                    Some(target_id),
                    "One or more fill boundaries do not join. No closing edge was invented",
                )?;
            }
            Geometry::Fill {
                loops: boundaries.loops,
                closed: boundaries.closed,
                reordered_loops: boundaries.reordered,
                pattern: style.fill_pattern.clone(),
                pattern_lines: pattern_lines.unwrap_or_default(),
            }
        } else if target
            .record("DEFINED_SYMBOL")
            .and_then(|s| s.id(1))
            .is_some_and(|i| doc.record(i, "PRE_DEFINED_TERMINATOR_SYMBOL").is_some())
        {
            for geometry in annotations::terminator(doc, target, transform)? {
                self.budget.emit()?;
                self.drawing.entities.push(Item {
                    source: source.clone(),
                    style: style.clone(),
                    geometry,
                });
            }
            return Ok(());
        } else if let Some(symbol) = target.record("DEFINED_SYMBOL") {
            let marker = symbol
                .id(1)
                .and_then(|i| doc.record(i, "PRE_DEFINED_POINT_MARKER_SYMBOL"))
                .and_then(|r| r.string(0));
            if marker != Some("dot") {
                return Err(Unsupported("Unsupported defined symbol"));
            }
            let position = symbol
                .id(2)
                .and_then(|i| doc.record(i, "SYMBOL_TARGET"))
                .and_then(|r| r.id(1))
                .and_then(|axis| doc.record(axis, "AXIS2_PLACEMENT_2D"))
                .and_then(|r| r.id(1))
                .and_then(|id| doc.point(id))
                .ok_or(Invalid("Missing point marker position"))?;
            self.budget.emit()?;
            let position = transform.point(position);
            if !finite(position) {
                return Err(Invalid("Non-finite point marker"));
            }
            Geometry::Point { position }
        } else {
            let mut skipped = Vec::new();
            let closures = self.budget.closures;
            let mut segments = Curves {
                partial: Some(&mut skipped),
                doc,
                transform,
                budget: &mut self.budget,
            }
            .collect(target_id)?;
            let complete = skipped.is_empty();
            for (bad_id, problem) in skipped {
                self.failed(bad_id, problem)?;
            }
            let flags = context
                .annotation
                .as_ref()
                .and_then(|a| a.split_flags)
                .filter(|_| segments.len() == 2);
            let widths = if complete
                && (target.record("POLYLINE").is_some()
                    || target.record("COMPOSITE_CURVE").is_some())
                && segments.iter().all(|segment| {
                    matches!(
                        segment.geometry,
                        Geometry::Line { .. }
                            | Geometry::Polyline { .. }
                            | Geometry::Arc { .. }
                            | Geometry::Ellipse { .. }
                    )
                }) {
                super::style::segment_widths(doc, &source.style_ids)
            } else {
                None
            };
            let closing = widths
                .as_deref()
                .and_then(|w| super::curves::closing_edge(doc, target_id, &mut segments, w));
            let closure_note =
                "Recovered the closing edge from a KOSCAD 1.1 repeated first reference";
            if let Some(id) = closing {
                self.budget.closures += 1;
                self.warn("inferred-closing-edge", Some(id), closure_note)?;
            }
            // A single polyline carries the whole list. In a composite
            // each emitted edge has its own pair. Do not guess a mapping
            // if edges were missing, nested or otherwise inconsistent.
            let edge_count = |g: &Geometry| match g {
                Geometry::Polyline { points, .. } => points.len() - 1,
                _ => 1,
            };
            let widths = widths.and_then(|mut w| {
                let count = segments
                    .iter()
                    .map(|s| edge_count(&s.geometry))
                    .sum::<usize>();
                // A repeated closing reference can carry a redundant
                // width pair. Only the constant-width case is unambiguous.
                if w.len() == count + self.budget.closures - closures
                    && w.iter().flatten().all(|v| *v == w[0][0])
                {
                    w.truncate(count);
                }
                (w.len() == count).then_some(w)
            });
            let closing_index = closing.map(|_| segments.len() - 1);
            let mut at = 0;
            for (i, segment) in segments.into_iter().enumerate() {
                if let Some(w) = &widths {
                    let end = at + edge_count(&segment.geometry);
                    source.segment_widths = w[at..end].to_vec();
                    at = end;
                }
                source.visible = visible;
                if flags.is_some_and(|flags| !flags[i]) {
                    self.drawing.hidden_count += 1;
                    if !self.options.include_hidden {
                        continue;
                    }
                    source.visible = false;
                }
                source.entity_id = segment.id;
                if closing_index == Some(i) {
                    source.approximation = Some(closure_note);
                }
                self.drawing.entities.push(Item {
                    source: source.clone(),
                    style: style.clone(),
                    geometry: segment.geometry,
                });
            }
            return Ok(());
        };
        self.drawing.entities.push(Item {
            source,
            style,
            geometry,
        });
        Ok(())
    }
}
