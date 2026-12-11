import io, os, glob
import zstandard as zstd

root = os.path.expanduser(r'~\.dsh\sessions\--D-plannotator--')
markers = [b'task-2', b'task-3', b'ci-unit-survey', b'review-tooling', b't08-ci-survey', b't09-review-tooling', b'prelint']
results = []
for p in glob.glob(os.path.join(root, '*', 'session.v4.jsonl.zstd')):
    size = os.path.getsize(p)
    if size > 5 * 1024 * 1024:
        continue
    try:
        with open(p, 'rb') as f:
            dctx = zstd.ZstdDecompressor()
            raw = dctx.decompress(f.read(), max_output_size=200 * 1024 * 1024)
    except Exception as e:
        results.append((p, 'ERR ' + str(e)[:60]))
        continue
    hits = [m.decode() for m in markers if m in raw]
    if hits:
        results.append((p, ','.join(hits)))
for p, hits in results:
    print(os.path.basename(os.path.dirname(p)), hits)
