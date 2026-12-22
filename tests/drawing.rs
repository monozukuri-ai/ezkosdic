use ezkosdic::{
    drawing::{DrawingOptions, Geometry, Space},
    parse, Options,
};

fn example() -> ezkosdic::Document {
    parse(
        include_bytes!("../examples/layout.stp").to_vec(),
        Options::default(),
    )
    .unwrap()
}

#[test]
fn paper_space_preserves_measurements_and_clips_only_the_detail() {
    let document = example();
    let paper = document
        .to_drawing(DrawingOptions {
            space: Space::Paper,
            ..DrawingOptions::default()
        })
        .unwrap();
    assert!(paper.diagnostics.is_empty());
    assert_eq!(paper.sheets[0].size, Some([210., 148.]));
    assert_eq!(paper.views.len(), 2);
    assert_eq!(
        paper.views[1].model_to_paper.unwrap().point([85., 39.]),
        [165., 76.]
    );
    assert_eq!(
        paper.callouts.iter().map(|c| c.kind).collect::<Vec<_>>(),
        ["linear", "linear", "leader"]
    );
    let measure = &paper.callouts[0].measurements[0];
    assert_eq!(measure.value, 60.);
    assert_eq!(measure.reference_points, [[34., 73.], [94., 73.]]);
    assert_eq!(paper.hidden_count, 3);
    assert_eq!((paper.clipped_count, paper.outside_count), (7, 5));
    let mut lines = paper
        .entities
        .iter()
        .filter(|e| e.source.view_id == Some(21))
        .filter_map(|e| {
            if let Geometry::Line { start, end } = e.geometry {
                Some((start, end))
            } else {
                None
            }
        });
    assert_eq!(lines.next(), Some(([165., 45.], [165., 107.])));
    assert_eq!(lines.next(), Some(([134., 76.], [196., 76.])));
    assert!(lines.next().is_none());
}

#[test]
fn clipping_does_not_modify_model_coordinates() {
    let document = example();
    for space in [Space::Model, Space::Paper] {
        let drawing = document
            .to_drawing(DrawingOptions {
                space,
                view_id: Some(21),
                no_clip: true,
                ..DrawingOptions::default()
            })
            .unwrap();
        assert_eq!(drawing.views.len(), 1);
        assert_eq!(drawing.clipped_count, 0);
        assert!(drawing.callouts.is_empty());
        assert_eq!(drawing.entities.len(), 10);
        let original = drawing
            .entities
            .iter()
            .find(|e| e.source.item_id == 343)
            .unwrap();
        let Geometry::Line { start, end } = original.geometry else {
            panic!("missing center line")
        };
        if space == Space::Paper {
            assert_eq!((start, end), ([-35., 76.], [215., 76.]));
        } else {
            assert_eq!((start, end), ([5., 39.], [105., 39.]));
        }
    }
}
