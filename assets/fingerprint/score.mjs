// Driver chấm fingerprint model: đọc yêu cầu JSON từ stdin, ghi kết quả JSON ra stdout.
//
// Toán chấm là của gói `lmfpd` (Dubias / lm.ikale.io, MIT — xem LICENSE.lmfpd cạnh file này),
// nằm trong <pkgDir> do fingerprint.py tải về và kiểm tra sha256. File này chỉ nạp dữ liệu,
// gọi analyzeSharedOutputs cho từng vòng (đúng 3 câu trả lời) và trả danh sách xếp hạng đầy đủ.
// allowPartial: vòng chỉ còn 1–2 câu trả lời đủ số vẫn được xếp hạng (decision "partial") nhưng không có
// độ tin cậy — fingerprint.py báo "unsure" kèm tên gần nhất, như exo-switch (analyze(outputs, strict=false)).
//
//   node score.mjs <pkgDir> [dataDir] < request.json
//   request : {"rounds": [[{"text": "...", "expected_count": 300} x 3], ...]}
//   response: {"ok": true, "bank_built_at": ..., "models": N, "rounds": [analysis | {"ok": false, "error": ...}]}
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const [pkgDir, dataDir = join(pkgDir || ".", "data")] = process.argv.slice(2);
const emit = (value) => process.stdout.write(JSON.stringify(value));

try {
  if (!pkgDir) throw new Error("missing package directory");
  const request = JSON.parse(readFileSync(0, "utf8"));
  const rounds = Array.isArray(request.rounds) ? request.rounds : [];
  if (!rounds.length || rounds.length > 10) throw new Error("expected 1..10 rounds");
  for (const outputs of rounds) {
    if (!Array.isArray(outputs) || outputs.length !== 3) throw new Error("each round needs exactly 3 answers");
    for (const output of outputs) {
      if (!output || typeof output.text !== "string" || output.text.length > 2e6) throw new Error("bad answer");
      if (!Number.isSafeInteger(output.expected_count) || output.expected_count <= 0) throw new Error("bad expected_count");
    }
  }

  const codec = await import(pathToFileURL(join(pkgDir, "bin", "fpd-v7qh6e8w.js")).href);
  const detector = await import(pathToFileURL(join(pkgDir, "bin", "fpd-r7exp63t.js")).href);
  const artifact = codec.decodeDetector(new Uint8Array(readFileSync(join(dataDir, "shared_detector.bin"))));
  const bank = JSON.parse(readFileSync(join(dataDir, "unified_bank.json"), "utf8"));
  if (!detector.supportsSharedDetector(bank, artifact)) {
    throw new Error("The reference bank does not match the detector.");
  }

  const analyses = rounds.map((outputs) => {
    try {
      const a = detector.analyzeSharedOutputs(outputs, bank, artifact, { allowPartial: true });
      return {
        ok: true,
        // A complete round carries no `decision` field in lmfpd; only the early exits do.
        decision: a.decision || "ranked",
        prediction: a.prediction || "",
        prediction_name: a.prediction_name || "",
        family_name: a.family_prediction_name || "",
        probability: typeof a.probability === "number" ? a.probability : null,
        probability_status: a.probability_status || "unavailable",
        used_outputs: a.used_outputs,
        sequence: a.sequence || null,
        reason: a.evidence && a.evidence.reason || "",
        diagnostics: a.diagnostics || [],
        ranked: (a.results || []).map((r) => ({
          model: r.model, name: r.display_name, family: r.family_name,
          p: typeof r.probability === "number" ? r.probability : null,
        })),
      };
    } catch (e) {
      return { ok: false, error: String((e && e.message) || e) };
    }
  });

  emit({
    ok: true,
    bank_built_at: bank.built_at || null,
    models: artifact.model_ids.length,
    rerank: !!artifact.rerank,
    rounds: analyses,
  });
} catch (e) {
  emit({ ok: false, error: String((e && e.message) || e) });
  process.exitCode = 1;
}
