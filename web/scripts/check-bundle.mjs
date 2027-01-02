// Fails if the JavaScript of a build is over the limit: node check-bundle.mjs <directory>
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

const LIMIT_BYTES = 150_000;

function main(directory) {
  let names;
  try {
    names = readdirSync(directory, { recursive: true }).filter((name) => name.endsWith(".js"));
  } catch {
    return `no build in ${directory}`;
  }
  // Without this check, a build in another place would count as 0 bytes and pass.
  if (names.length === 0) return `no JavaScript in ${directory}`;
  const size = names.reduce(
    (total, name) => total + gzipSync(readFileSync(join(directory, name))).length,
    0,
  );
  console.log(`JavaScript with gzip: ${size} of ${LIMIT_BYTES} bytes`);
  return size > LIMIT_BYTES ? "the JavaScript is over the limit" : undefined;
}

const problem = main(process.argv[2]);
if (problem) {
  console.error(`FAIL check-bundle: ${problem}`);
  process.exitCode = 1;
}
