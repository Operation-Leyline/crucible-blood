# Generated code

Blood has no build scripts, so nothing generates code while you build. Run `crucible generate` after each change to the model, and commit what it writes.

```sh
crucible generate blood model --out service/crucible_service.blood
crucible generate blood model --client --out hello-sdk
```

Do not edit the files. Generating again replaces them. In a package, such as a client, files you added stay: `.crucible` in its folder records which files are generated.

## Checking for stale code

Add `--check` to the same command. It writes nothing, names each file that is `missing`, `stale` or `extra`, and ends with status 1 if there is one:

```console
$ crucible generate blood model --out service/crucible_service.blood --check
stale service/crucible_service.blood
1 generated file is out of date; run the same command without `--check`
```

Give it the same options as when you generated: they decide what the files hold.

Run it in CI, before the tests:

```sh
crucible check model
crucible generate blood model --out service/crucible_service.blood --check
crucible generate blood model --client --out hello-sdk --check
blood check
blood test
```

`--check` is for `generate blood`. For another language, generate and let Git compare. This also notices new files:

```sh
crucible generate ts model --package-name hello-client --out ts-client
test -z "$(git status --porcelain -- ts-client)"
```

## The version of the generator

A new Crucible can write other code for the same model, so everyone who generates should use the same one. In CI, build the CLI from the commit in your `package.blood`, and keep it in a cache under that commit. It takes about two minutes to build.

To move to a newer commit of this repository:

1. Build its CLI, and generate again.
2. Set the new `rev` in every `package.blood` that names this repository. They must all be the same.
3. Run `blood pkg lock`, then your tests.

## Changes that break callers

`crucible diff old new` compares two versions of a model and reports what would break a caller. See [API policy and compatibility](https://github.com/Operation-Leyline/crucible/blob/main/docs/api-policy.md).
