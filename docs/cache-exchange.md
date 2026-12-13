# Exchange trusted cache results

Use an exchange to seed a second cache with selected stage results. Praxic only reads and writes local files. You choose how to move the directory. There is no network service, automatic sharing, archive extraction or stage execution.

**Import only from a producer you trust.** Anyone can create a consistent manifest and matching files for an arbitrary request key. Checksums detect corruption but cannot authenticate the producer, prove that a command ran or establish scientific validity. Keep the directory private and unchanged while verifying or importing.

## Transfer a result

Find a request key with `praxic cache inspect`. On the producing machine, give a new directory name and a full key or unique lowercase hexadecimal prefix.

```sh
praxic exchange export results --cache-dir ./source --key 0123456789ab
praxic exchange verify results --json
```

Repeat `--key` to select more results, or use `--all` alone for all standard hashed requests. Empty selections, missing or ambiguous prefixes and existing export directories fail. Short custom keys from low-level cache calls are outside this format.

Review the manifest and output files before sharing. After copying the whole directory to the receiving machine, run

```sh
praxic exchange verify results
praxic exchange import results --cache-dir ./destination --json
```

The standalone wheel uses `praxic-cache` in place of `praxic`. All three actions accept `--json`. Verification lists keys, unique object count and total object bytes without opening a cache. Import repeats verification and reports how many requests were added or already present. Omit `--cache-dir` to use the normal cache default.

## Python

```python
from praxic.exchange import export_exchange, import_exchange, verify_exchange

export_exchange("./source", "results", keys=["0123456789ab"])
print(verify_exchange("results"))
print(import_exchange("./destination", "results"))
```

For the standalone wheel import from `praxic_cache.exchange`. The first argument to export and import can be a cache path, a `Cache` instance or `None` for the default. Use `all_requests=True` instead of `keys` for a complete export. Each call returns a dictionary with `request_keys`, `objects` and `size_bytes`. Import adds `imported` and `reused` counts.

## What travels

Version 1 contains exactly `manifest.json` and `objects/`. The manifest has `format` equal to `praxic-cache-exchange`, integer `version` 1, a `requests` map indexed by full request key and `requests_blake3` computed with Praxic's `blake3_json(requests)`. Each entry carries the stage name, code hash, input content IDs, settings, complete stage `info`, output metadata and any recorded list of nondeterministic outputs. Each distinct output filename is its BLAKE3 content ID plus extension. Verification checks the exact file set, sizes and hashes and rejects links.

**Settings, names, stage-provided info and output bytes are shared verbatim.** They can contain sensitive data, paths, credentials or application timings. Inspect them yourself. The exporter omits execution commands, hostnames, environment, paths, timestamps and benchmark data. Imported records carry `execution["imported"] = True` and contribute no local measurement history. Treat any timing in stage `info` as historical.

A later identical request can hit the destination cache. Use `require_cached=True` with `Cache.run` to prevent execution on a miss. You still need matching code, inputs, settings, output specifications and explicit environment overrides to obtain the same key. The exchange carries only selected outputs. It does not recursively include upstream stages, raw inputs or executables.

## Storage and conflicts

You can export after saving a run and import into a cache with saved runs.
A local cache object may share a read-only inode with a run bundle. Export
copies its bytes and checks the copy against the content ID. Import rechecks
any existing object before reuse. Transport files and request records must
still be regular files without other links.

Import checks all existing targets before publishing. Identical portable records retain their local execution metadata. Conflicting records and damaged objects fail without replacement. Import requires hard links within the destination cache and stages copies of missing objects locally. It skips eviction even if the cache has a size limit. Allow enough space and use normal cache cleanup afterwards if needed.

Use a quiet destination. Import holds the cache lock while checking and publishing, refuses active worker pools and relies on exclusive access for lock mode `none`. Publication is atomic per file. An interruption can leave a subset of files in the cache. Objects are published before requests.
