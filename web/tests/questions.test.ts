// Which questions get a text box and what its hint says.
import { test } from "node:test";
import assert from "node:assert/strict";
import { answerPlaceholder, isShopQuestion, openQuestions, questionField, reasonedQuestion } from "../src/flags.ts";
import type { Draft } from "../src/types.ts";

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

test("geometry and route questions are answered with a reason; answered ones leave the open list", () => {
  const geo = "Geometry: 4 small solid bodies beside the main body (inserts / pins / fasteners?) were left out of the feature analysis; confirm on the print.";
  const weld = "No work center for welding the members: shop has no weld work center.";
  assert.ok(reasonedQuestion(geo) && reasonedQuestion(weld));
  assert.ok(reasonedQuestion("The part may not be one machined body from one stock (14 solid bodies): confirm the route."));
  assert.ok(!reasonedQuestion("Material not specified: choose the material."));
  const d = { routing: { questions: [geo, weld] }, edits: [{ kind: "question_answer", text: geo, by: "j", at: "", reason: "bought inserts" }] } as unknown as Draft;
  assert.deepEqual(openQuestions(d), [[1, weld]]);
});
