import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  WEBDAV_PROVIDERS,
  applyWebDavProviderDefaults,
  getWebDavProvider,
  isValidWebDavUrl,
  normalizeWebDavUrl,
  webdavCredentialIdentity,
} from "../src/utils/webdavProviders.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const localesDir = path.resolve(__dirname, "../src/locales");

test("WEBDAV_PROVIDERS includes common services with accurate defaults", () => {
  const ids = WEBDAV_PROVIDERS.map((item) => item.id);
  for (const required of ["other", "jianguoyun", "nextcloud", "owncloud", "synology", "alist", "koofr", "infinicloud"]) {
    assert.ok(ids.includes(required), `missing provider ${required}`);
  }
  assert.equal(getWebDavProvider("jianguoyun").defaultUrl, "https://dav.jianguoyun.com/dav/");
  assert.equal(getWebDavProvider("koofr").defaultUrl, "https://app.koofr.net/dav/Koofr");
  assert.equal(getWebDavProvider("unknown").id, "other");
});

test("applyWebDavProviderDefaults switches preset URLs without clobbering custom URLs", () => {
  const initial = { provider: "other", url: "" };
  const toJianguoyun = applyWebDavProviderDefaults(initial, "jianguoyun", "other");
  assert.equal(toJianguoyun.provider, "jianguoyun");
  assert.equal(toJianguoyun.url, "https://dav.jianguoyun.com/dav/");

  const toKoofr = applyWebDavProviderDefaults(toJianguoyun, "koofr", "jianguoyun");
  assert.equal(toKoofr.provider, "koofr");
  assert.equal(toKoofr.url, "https://app.koofr.net/dav/Koofr");

  const toSynology = applyWebDavProviderDefaults(toKoofr, "synology", "koofr");
  assert.equal(toSynology.provider, "synology");
  assert.equal(toSynology.url, "");

  const custom = { provider: "other", url: "https://nas.home.arpa:5006/dav/" };
  const kept = applyWebDavProviderDefaults(custom, "nextcloud", "other");
  assert.equal(kept.provider, "nextcloud");
  assert.equal(kept.url, "https://nas.home.arpa:5006/dav/");
});

test("WebDAV URL validation and credential identity match backend rules", () => {
  assert.equal(normalizeWebDavUrl("https://DAV.JIANGUOYUN.COM:443/dav/"), "https://dav.jianguoyun.com/dav");
  assert.equal(normalizeWebDavUrl("http://192.168.1.10:5005/"), "http://192.168.1.10:5005");
  assert.equal(normalizeWebDavUrl("http://nas:80/webdav/"), "http://nas/webdav");
  assert.equal(normalizeWebDavUrl("http://[::1]:8080/dav/"), "http://[::1]:8080/dav");
  assert.equal(
    normalizeWebDavUrl("https://cloud.example.com/remote.php/dav/files/alice/"),
    "https://cloud.example.com/remote.php/dav/files/alice"
  );

  for (const invalid of [
    "",
    "dav.example.com/dav",
    "ftp://dav.example.com/dav",
    "https://user:pass@dav.example.com/dav",
    "https://dav.example.com/dav?x=1",
    "https://dav.example.com/dav#hash",
    "https://dav.example.com/dav/../secret",
    "https://dav.example.com/dav/./x",
    "https://dav.example.com/dav/a%2fb",
    "https://dav.example.com/dav\\sub",
    "https://bad host/dav",
  ]) {
    assert.equal(isValidWebDavUrl(invalid), false, `expected invalid URL: ${invalid}`);
  }

  assert.equal(
    webdavCredentialIdentity({ url: "https://dav.example.com:443/dav/", username: "alice", verify_tls: true }),
    webdavCredentialIdentity({ url: "https://DAV.EXAMPLE.COM/dav", username: " alice ", verify_tls: undefined })
  );
  assert.notEqual(
    webdavCredentialIdentity({ url: "https://dav.example.com/dav", username: "alice", verify_tls: true }),
    webdavCredentialIdentity({ url: "https://dav.example.com/dav", username: "alice", verify_tls: false })
  );
});

test("all WebDAV providers have localized names and three-part setup guides in zh-CN and en", () => {
  for (const file of ["zh-CN.yaml", "en.yaml"]) {
    const content = fs.readFileSync(path.join(localesDir, file), "utf8").replace(/\r\n/g, "\n");
    const providersBlock = content.split("  webdavProviders:\n")[1]?.split("  webdavGuides:\n")[0] || "";
    const guidesBlock = content.split("  webdavGuides:\n")[1]?.split("  s3ProviderRule:")[0] || "";
    const guides = {};
    let current = null;
    for (const line of guidesBlock.split("\n")) {
      const providerMatch = line.match(/^ {4}([a-z0-9]+):$/);
      if (providerMatch) {
        current = providerMatch[1];
        guides[current] = {};
        continue;
      }
      const fieldMatch = line.match(/^ {6}([A-Za-z]+): (.+)$/);
      if (current && fieldMatch) {
        guides[current][fieldMatch[1]] = fieldMatch[2];
      }
    }
    for (const { id } of WEBDAV_PROVIDERS) {
      assert.match(providersBlock, new RegExp(`^    ${id}: .+$`, "m"), `${file} missing webdavProviders.${id}`);
      assert.ok(guides[id], `${file} missing webdavGuides.${id}`);
      for (const field of ["url", "credentials", "tips"]) {
        assert.ok(guides[id][field]?.trim(), `${file} missing webdavGuides.${id}.${field}`);
      }
    }
  }
});
