// Which questions get a text box and what its hint says.
import { test } from "node:test";
import assert from "node:assert/strict";
import { answerPlaceholder, isShopQuestion, questionField } from "../src/flags.ts";

test("a missing work center is answered on the Shop page, not in a text box", () => {
  assert.ok(isShopQuestion("No work center for lay-up: add a work center of kind 'layup' on the Shop page."));
  assert.ok(isShopQuestion("No outside-processing work center for anodize."));
  assert.ok(!isShopQuestion("Material not specified: choose the material."));
});

test("the hint follows the question and the process family", () => {
  assert.equal(answerPlaceholder("Lot quantity not specified", questionField("Lot quantity not specified")), "Lot size, pcs");
  assert.match(answerPlaceholder("Material not specified", "material", "routed_panel"), /sheet, laminate or print/);
  assert.equal(answerPlaceholder("Material not specified", "material", null), "Material as the shop names it");
  assert.doesNotMatch(answerPlaceholder("Material not specified", "material", "printed"), /AL6061/);
});
