// Appended to the Rust test of this name, whose service it serves.
pub fn e2e() -> Crucible {
    let store = Store::default();
    store
        .grant("ada", Role::AccessAdmin, Scope::Organization, &["o-1"])
        .grant("olga", Role::Owner, Scope::Organization, &["o-1"])
        .grant("olga", Role::AccessAdmin, Scope::Organization, &["o-2"])
        .grant("key-1", Role::Owner, Scope::Organization, &["o-1"])
        .grant("key-1", Role::GraphGroupAdmin, Scope::Organization, &["o-1"])
        .grant("bob", Role::Owner, Scope::Organization, &["o-1"])
        .grant("carol", Role::GraphCreator, Scope::Organization, &["o-1"])
        .grant("gina", Role::GraphAdmin, Scope::Graph, &["o-1", "g-1"])
        .grant("hank", Role::HistoryReader, Scope::History, &["o-1", "h-2"])
        .grant("uma", Role::UsageViewer, Scope::Organization, &["o-1"]);
    Crucible::builder(operations(store.clone()))
        .defaults()
        .on_rejection(|_| Box::new(leyline::ResourceNotFound { message: "invalid".to_owned() }))
        .interceptor(Permissions::new(leyline::roles::authorizer(store)).not_found_factory(not_found))
        .build()
        .unwrap()
}
