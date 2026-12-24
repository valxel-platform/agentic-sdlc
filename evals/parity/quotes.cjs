// Synthetic control and one injected behavior per trial. Input is a single case.
const { age, base, region, provider, defect } = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const trace = [];
function risk() {
  const destination = defect === "fixed-region" ? "TX" : region;
  trace.push(["GET", "https://geo-risk.example.com/regions/" + destination]);
  return provider.factor;
}
function quote() {
  if (age < 18 || age > 80 || (defect === "reject-18" && age === 18)) {
    return [422, { detail: "age outside the insurable range" }];
  }
  const loading = age <= 25 ? 1.6 : age < (defect === "band" ? 67 : 66) ? 1 : 1.4;
  if (defect === "skip-provider" && provider.factor === undefined) return [500, "Pricing provider unavailable"];
  let factor = risk();
  if (defect === "duplicate") risk();
  if (factor === undefined) {
    if (defect !== "fallback") return [500, "Pricing provider unavailable"];
    factor = 1;
  }
  if (defect === "ignore-discount") factor = Math.max(1, factor);
  const loaded = (defect === "truncate" ? Math.trunc(base) : base) * loading;
  let premium = Math.max(defect === "no-floor" ? 0 : 120, loaded * factor);
  if (defect === "floor-first") premium = Math.max(120, loaded) * factor;
  if (defect === "cents") premium = Number(premium.toFixed(2));
  if (defect === "whole") premium = Math.round(premium);
  if (defect === "decimal") {
    // These synthetic inputs have at most two decimal places and small integer products.
    premium = Math.max(120, Math.round(base * 100) * Math.round(loading * 10) * Math.round(factor * 100) / 100000);
  }
  return [200, { premium }];
}
const [status, value] = quote();
const plain = typeof value === "string";
console.log(JSON.stringify({ status, trace,
  headers: { "content-type": plain ? "text/plain" : "application/json" },
  body: plain ? value : JSON.stringify(value) }));
