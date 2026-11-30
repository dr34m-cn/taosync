import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  S3_PROVIDERS,
  applyS3ProviderDefaults,
  getS3Provider,
  isValidS3Bucket,
  isValidS3Endpoint,
  isValidS3Region,
  normalizeS3Endpoint,
  s3CredentialIdentity,
} from "../src/utils/s3Providers.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const localesDir = path.resolve(__dirname, "../src/locales");

test("S3_PROVIDERS includes expected providers with accurate defaults", () => {
  const ids = S3_PROVIDERS.map((item) => item.id);
  for (const required of ["oss", "cos", "obs", "bos", "qiniu", "aws", "gcp", "oci", "ibm", "r2", "b2", "minio", "other"]) {
    assert.ok(ids.includes(required), `missing provider ${required}`);
  }
  assert.equal(getS3Provider("oss").defaultPathStyle, false);
  assert.equal(getS3Provider("cos").defaultPathStyle, false);
  assert.equal(getS3Provider("obs").defaultPathStyle, false);
  assert.equal(getS3Provider("bos").defaultPathStyle, false);
  assert.equal(getS3Provider("oci").defaultPathStyle, true);
  assert.equal(getS3Provider("gcp").defaultPathStyle, true);
  assert.equal(getS3Provider("gcp").defaultEndpoint, "https://storage.googleapis.com");
  assert.equal(getS3Provider("aws").endpointOptional, true);
  assert.equal(getS3Provider("unknown").id, "other");
});

test("applyS3ProviderDefaults updates provider defaults without overwriting custom inputs", () => {
  const initial = {
    provider: "oss",
    endpoint: "",
    region: "",
    bucket: "demo",
    force_path_style: false,
  };
  const switchedToGcp = applyS3ProviderDefaults(initial, "gcp", "oss");
  assert.equal(switchedToGcp.provider, "gcp");
  assert.equal(switchedToGcp.endpoint, "https://storage.googleapis.com");
  assert.equal(switchedToGcp.region, "auto");
  assert.equal(switchedToGcp.force_path_style, true);

  const switchedToOci = applyS3ProviderDefaults(switchedToGcp, "oci", "gcp");
  assert.equal(switchedToOci.provider, "oci");
  assert.equal(switchedToOci.endpoint, "");
  assert.equal(switchedToOci.region, "");
  assert.equal(switchedToOci.force_path_style, true);

  const custom = {
    provider: "oss",
    endpoint: "https://custom.example.com",
    region: "cn-shanghai",
    force_path_style: false,
  };
  const keptCustom = applyS3ProviderDefaults(custom, "cos", "oss");
  assert.equal(keptCustom.endpoint, "https://custom.example.com");
  assert.equal(keptCustom.region, "cn-shanghai");
  assert.equal(keptCustom.force_path_style, false);
});

test("endpoint, region, bucket validation and credential identity match backend rules", () => {
  const fakeSecret = `fe${"a".repeat(62)}`;
  assert.equal(normalizeS3Endpoint({ provider: "aws", region: "AP-NORTHEAST-1", endpoint: "" }), "https://s3.ap-northeast-1.amazonaws.com");
  assert.equal(normalizeS3Endpoint({ provider: "gcp", endpoint: "" }), "https://storage.googleapis.com");
  assert.equal(normalizeS3Endpoint({ provider: "minio", endpoint: "http://192.168.1.5:9000/" }), "http://192.168.1.5:9000");
  assert.equal(normalizeS3Endpoint({ provider: "minio", endpoint: "http://minio:9000" }), "http://minio:9000");
  assert.equal(normalizeS3Endpoint({ provider: "minio", endpoint: "http://[::1]:9000" }), "http://[::1]:9000");
  assert.equal(normalizeS3Endpoint({ provider: "r2", endpoint: `https://${"a".repeat(32)}.r2.cloudflarestorage.com/` }), `https://${"a".repeat(32)}.r2.cloudflarestorage.com`);
  assert.equal(normalizeS3Endpoint({ provider: "oss", endpoint: "oss-cn-hangzhou.aliyuncs.com" }), null);
  assert.equal(normalizeS3Endpoint({ provider: "r2", endpoint: fakeSecret }), null);
  assert.equal(normalizeS3Endpoint({ provider: "r2", endpoint: `https://${fakeSecret}` }), null);
  assert.equal(normalizeS3Endpoint({ provider: "r2", endpoint: `https://${fakeSecret}.r2.cloudflarestorage.com` }), null);
  assert.equal(normalizeS3Endpoint({ provider: "r2", endpoint: "https://AKIAEXAMPLE12345" }), null);
  assert.equal(normalizeS3Endpoint({ provider: "oss", endpoint: "https://oss-cn-hangzhou.aliyuncs.com/path" }), null);
  assert.equal(normalizeS3Endpoint({ provider: "oss", endpoint: "https://user:pass@oss-cn-hangzhou.aliyuncs.com" }), null);

  assert.equal(isValidS3Endpoint("", "aws"), true);
  assert.equal(isValidS3Endpoint("", "gcp"), true);
  assert.equal(isValidS3Endpoint("", "oss"), false);
  assert.equal(isValidS3Endpoint(fakeSecret, "r2"), false);
  assert.equal(isValidS3Region("", "gcp"), true);
  assert.equal(isValidS3Region("", "oss"), false);
  assert.equal(isValidS3Region("cn-hangzhou", "oss"), true);
  assert.equal(isValidS3Region("bad region", "oss"), false);
  assert.equal(isValidS3Bucket("my-bucket-1250000000", false), true);
  assert.equal(isValidS3Bucket(fakeSecret, false), false);
  assert.equal(isValidS3Bucket("bad/bucket"), false);

  assert.equal(
    s3CredentialIdentity({ provider: "aws", region: "us-east-1", endpoint: "", access_key_id: "AK" }),
    s3CredentialIdentity({ provider: "aws", region: "us-east-1", endpoint: "https://s3.us-east-1.amazonaws.com/", access_key_id: "AK" })
  );
  assert.notEqual(
    s3CredentialIdentity({ provider: "oss", endpoint: "https://oss-cn-hangzhou.aliyuncs.com", access_key_id: "AK" }),
    s3CredentialIdentity({ provider: "oss", endpoint: "https://evil.example.com", access_key_id: "AK" })
  );
});

test("all S3 providers have localized names and three-part setup guides in zh-CN and en", () => {
  for (const file of ["zh-CN.yaml", "en.yaml"]) {
    const content = fs.readFileSync(path.join(localesDir, file), "utf8").replace(/\r\n/g, "\n");
    const providersBlock = content.split("  s3Providers:\n")[1]?.split("  s3Guides:\n")[0] || "";
    const guidesBlock = content.split("  s3Guides:\n")[1]?.split("  optional:")[0] || "";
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
    for (const { id } of S3_PROVIDERS) {
      assert.match(providersBlock, new RegExp(`^    ${id}: .+$`, "m"), `${file} missing s3Providers.${id}`);
      assert.ok(guides[id], `${file} missing s3Guides.${id}`);
      for (const field of ["credentials", "endpoint", "bucketRegion"]) {
        assert.ok(guides[id][field]?.trim(), `${file} missing s3Guides.${id}.${field}`);
      }
    }
  }
});
