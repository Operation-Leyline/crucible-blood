//! The Rust client of `e2e/floats`: the same calls as the Blood client's (`floats_client`), in the
//! same order, against the server at the address it is given.
use std::collections::BTreeMap;

use crucible_client_runtime_rust::{Config, Error, Field};

mod generated {
    include!(concat!(env!("OUT_DIR"), "/e2e_floats_client.rs"));
}
use generated::*;

const SINGLES: [u32; 22] = [
    0x00000000, 0x80000000, 0x3f800000, 0xbf800000, 0x3dcccccd, 0x3eaaaaab, 0x4b800000, 0x7f7fffff,
    0xff7fffff, 0x00800000, 0x00000001, 0x007fffff, 0x358637bd, 0x358637bc, 0x33d6bf95, 0x3727c5ac,
    0x5368d4a5, 0x551184e6, 0x551184e7, 0x55b5e621, 0x5a0e1bca, 0x7e967699,
];

const DOUBLES: [f64; 11] = [
    0.0, -0.0, 1.0, 0.1, 1.0e-5, 1.0e-6, 1.0e15, 1.0e16, 1.0e300, 5.0e-324, 1.7976931348623157e308,
];

fn input(x: f32, d: f64) -> EchoInput {
    let named = BTreeMap::from([("a".to_owned(), x)]);
    EchoInput::builder()
        .label(x)
        .query(x)
        .queries(vec![x, x])
        .query_double(d)
        .header(x)
        .headers(vec![x, x])
        .header_double(d)
        .single(x)
        .singles(vec![x])
        .gaps(vec![None, Some(x)])
        .distinct(vec![x])
        .named(named.clone())
        .choice(Choice::Singles(vec![x]))
        .nested(Nested {
            value: Some(x).into(),
            named: Some(named).into(),
            next: Some(Box::new(Nested { value: Some(x).into(), named: None.into(), next: None.into() })).into(),
        })
        .assumed(x)
        .huge(x)
        .negative_zero(x)
        .whole(x)
        .precise(d)
        .build()
        .expect("every required member is set")
}

fn same(found: Field<f32>, sent: u32) -> bool {
    found.into_value().map(f32::to_bits) == Some(sent)
}

#[tokio::main]
async fn main() {
    let endpoint = std::env::args().nth(1).expect("an address");
    let client = FloatsClient::new(Config::new(endpoint));
    for (index, bits) in SINGLES.into_iter().enumerate() {
        let d = DOUBLES[index % DOUBLES.len()];
        let output = client.echo(input(f32::from_bits(bits), d)).await.expect("an answer");
        assert_eq!(output.label.to_bits(), bits);
        assert!(same(output.query, bits));
        assert!(same(output.header, bits));
        assert!(same(output.label_header, bits));
        assert!(same(output.single, bits));
        assert_eq!(output.assumed.to_bits(), bits);
        assert_eq!(output.precise.to_bits(), d.to_bits());
    }
    let refused = client
        .echo(
            EchoInput::builder()
                .label(1.0)
                .refuse(true)
                .single(-0.0)
                .singles(vec![1.0e38, 0.1])
                .header(1.0)
                .headers(vec![1.0e13, 1.0e-6])
                .assumed(0.1)
                .huge(1.0e38)
                .negative_zero(-0.0)
                .whole(1.0)
                .precise(0.1)
                .build()
                .expect("every required member is set"),
        )
        .await;
    let Err(Error::Service(failure)) = refused else { panic!("not refused") };
    let EchoError::Refused(error) = failure.error else { panic!("another error") };
    assert!(same(error.value, 0x80000000) && same(error.header, 1.0f32.to_bits()));
    println!("test result: ok. 1 passed; 0 failed");
}
