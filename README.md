# Learn Kedi by changing one thing

An interactive course for [Kedi](https://github.com/kedi-lang/kedi). Each lab is a small Kedi
program and the request it sends. You predict what happens, see what the model actually
receives, then change one thing at a time and watch the request change.

Every result was computed offline by Kedi itself with a scripted model: no key, no cost.

## Read it

Online: <https://kedi-lang.github.io/kedi-course/>. Or open `site/index.html` in a browser;
nothing is fetched from the network.

## Build it

```console
uv sync
.venv/bin/kedi-course build          # run every lab and write site/
.venv/bin/kedi-course build --check  # fail if site/ is stale
.venv/bin/kedi-course run program.kedi   # see what any program sends, offline
```

How to write a lesson: [AGENTS.md](AGENTS.md).
