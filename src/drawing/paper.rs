//! Mapping from a model window to the image in its view, then to the sheet.
//! Sheet coordinates are measured from the lower left of PRESENTATION_SIZE.
use super::math::*;
use super::Sheet;
use crate::{Document, Record};

pub(super) struct Mapping {
    pub matrix: Option<Transform>,
    pub corners: Option<[Point; 4]>,
    pub shared: bool,
}

fn shared_origin(doc: &Document, id: u64) -> Option<bool> {
    let axis = doc.record(id, "AXIS2_PLACEMENT_2D")?;
    Some(
        doc.point(axis.id(1)?)? == [0., 0.]
            && pair(doc.record(axis.id(2)?, "DIRECTION")?)? == [0., 0.],
    )
}

pub(super) fn view_placement(doc: &Document, id: u64) -> Option<Transform> {
    let (usage, target) = super::scene::mapped(doc.record(id, "MAPPED_ITEM")?)?;
    let origin = doc.record(usage, "CAMERA_USAGE")?.id(0)?;
    if shared_origin(doc, origin) == Some(true) {
        return Some(Transform::IDENTITY);
    }
    doc.symbol_transform(origin, target)
}

fn same_frame(a: Transform, b: Transform) -> bool {
    near(a.origin(), b.origin()) && near(a.x(), b.x())
}

pub(super) fn placement(
    doc: &Document,
    sheet: &Sheet,
    map_id: u64,
    camera: &Record,
    image_box: u64,
    to_paper: Transform,
) -> Option<Mapping> {
    let map = doc.record(map_id, "MAPPED_ITEM")?;
    let (usage, target) = super::scene::mapped(map)?;
    let origin = doc.record(usage, "CAMERA_USAGE")?.id(0)?;
    let target = doc.axis(target)?;
    let (input, window) = doc.planar_box(camera.id(1)?)?;
    let (size, image) = doc.planar_box(image_box)?;
    // KOSCAD can put the same sheet placement on both the image box
    // and the view target, with a zero-direction origin as a sentinel.
    // Only the symbol-library case also shares the model and sheet box.
    let placed = shared_origin(doc, origin) == Some(true) && same_frame(image, target);
    let shared =
        placed && same_frame(image, window) && sheet.frame.is_some_and(|s| same_frame(s, target));
    let frame = if placed {
        image
    } else {
        image.then(doc.axis(origin)?.inverse()?).then(target)
    }
    .then(to_paper);
    let corners = [[0., 0.], [size[0], 0.], size, [0., size[1]]].map(|p| frame.point(p));
    let usable = size.into_iter().all(|s| s > 0.) && corners.into_iter().all(finite);
    let matrix = if usable && input.into_iter().all(|s| s > 0.) {
        let t = window
            .inverse()?
            .then(frame.scale(size[0] / input[0], size[1] / input[1]));
        (t.is_finite() && t.inverse().is_some()).then_some(t)
    } else {
        None
    };
    Some(Mapping {
        matrix,
        corners: usable.then_some(corners),
        shared,
    })
}
