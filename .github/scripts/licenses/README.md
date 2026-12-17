# Static runtime notices

The builder copies only the selected upstream musl release and the GCC texts.
`platform.json` records the actual APK revisions, including Alpine backports.
The original Node.js, npm, Corepack and installed dependency notices remain
in their normal package locations. Keep applicable notices with redistributions,
including single-binary images.

- musl 1.2.5 and 1.2.6 source hashes were checked against Alpine's
  [3.22](https://github.com/alpinelinux/aports/blob/3.22-stable/main/musl/APKBUILD)
  and [3.24](https://github.com/alpinelinux/aports/blob/3.24-stable/main/musl/APKBUILD)
  recipes. Each COPYRIGHT is the upstream file. NOTICES contains deduplicated
  copyright and license comments, including architecture-specific sources
  that may be unused. The source URL and SHA-512 are at the top of each file.
- [GPLv3](https://github.com/gcc-mirror/gcc/blob/releases/gcc-14.2.0/COPYING3)
  and the [GCC Runtime Library Exception 3.1](https://github.com/gcc-mirror/gcc/blob/releases/gcc-14.2.0/COPYING.RUNTIME)
  cover GCC runtime components subject to the exception's terms, including
  its eligible compilation process requirement. Review the actual toolchain
  and any changes to compiler plugins or redistributed components.

For a new upstream musl version, check the Alpine source and patches on
both architectures. Supply the independently reviewed APKBUILD digest
to the importer from the repository root.

```sh
python3 -B .github/scripts/import-musl-notices.py "$source_tar_gz" "$version" "$sha512"
```

Review the diff for new terms and sources outside the importer's scope.
Do not infer a complete licensing review from the presence of these files.
Publishing a builder image entails separate obligations for its packages.
