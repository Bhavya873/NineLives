// The gzip size every size report uses (level 9), so their numbers compare.
import { gzipSync } from 'node:zlib';

/** Bytes `bytes` takes on the wire when gzipped. */
export const gzippedBytes = (bytes) => gzipSync(bytes, { level: 9 }).length;
