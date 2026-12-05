// The certificate status is worked out from the expiry date, so the seeded value cannot go stale.
import { test } from "node:test";
import assert from "node:assert/strict";
import { certificateStatus } from "../src/itom.mjs";

const NOW = Date.parse("2026-12-05T00:00:00Z");

test("a certificate past its expiry date is EXPIRED, whatever was seeded", () => {
  assert.equal(certificateStatus("VALID", "2026-10-16T12:00:00Z", NOW), "EXPIRED");
});
test("a certificate expiring within 30 days is EXPIRING", () => {
  assert.equal(certificateStatus("VALID", "2026-12-20T00:00:00Z", NOW), "EXPIRING");
});
test("a certificate well inside its validity is VALID", () => {
  assert.equal(certificateStatus("EXPIRED", "2027-08-02T12:00:00Z", NOW), "VALID");
});
test("other statuses (such as REVOKED) and missing dates are kept as seeded", () => {
  assert.equal(certificateStatus("REVOKED", "2027-08-02T12:00:00Z", NOW), "REVOKED");
  assert.equal(certificateStatus("VALID", null, NOW), "VALID");
});
