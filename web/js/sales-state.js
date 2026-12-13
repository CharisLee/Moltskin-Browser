/* In-memory lead table state and filter helpers. */
class SalesDrafts {
  #entries = new Map();
  #epoch = 0;
  #current = null;
  #requests = new Map();

  bind(leadId, profileId) {
    const key = JSON.stringify([leadId || "", profileId || ""]);
    if (this.#current?.key === key) return false;
    this.#epoch++;
    this.#requests.clear();
    if (!this.#entries.has(key)) this.#entries.set(key, { key, leadId, text: "", log: "", offer: "" });
    this.#current = this.#entries.get(key);
    return true;
  }

  get draft() { return this.#current; }

  ticket(kind) {
    const epoch = this.#epoch;
    if (!kind) return () => epoch === this.#epoch;
    const id = Symbol(kind);
    this.#requests.set(kind, id);
    return () => epoch === this.#epoch && this.#requests.get(kind) === id;
  }

  forget(leadId) {
    for (const [key, value] of this.#entries) {
      if (value.leadId === leadId) this.#entries.delete(key);
    }
    if (this.#current?.leadId === leadId) {
      this.#current = null;
      this.#epoch++;
    }
  }
}

const SALES_STAGE_GROUPS = {
  pending: new Set(["new", "to_contact"]),
  chatting: new Set(["chatting"]),
  quoted: new Set(["quoted", "negotiating"]),
  won: new Set(["won"]),
  lost: new Set(["lost"]),
};

function salesLeadMatchesStage(stage, group) {
  if (!group) return true;
  const set = SALES_STAGE_GROUPS[group];
  return set ? set.has(stage) : stage === group;
}

function filterSalesLeads(items, { query = "", channel = "", profile = "", jobId = "", tier = "", stageGroup = "" } = {}) {
  const needle = (query || "").trim().toLowerCase();
  const base = (items || []).filter((it) => {
    if (channel && it.channel !== channel) return false;
    if (profile && it.profile_id !== profile) return false;
    if (tier && it.intent_tier !== tier) return false;
    if (jobId === "__manual__") {
      if (it.discovery_job_id || (it.discovery_job_ids && it.discovery_job_ids.length)) return false;
    } else if (jobId) {
      const ids = it.discovery_job_ids || (it.discovery_job_id ? [it.discovery_job_id] : []);
      if (!ids.includes(jobId)) return false;
    }
    if (!needle) return true;
    return [
      it.name, it.company, it.role_title, it.social_handle, it.email, it.whatsapp,
      it.phone, it.country, it.profile_name, it.owner, it.last_message_snippet,
      it.notes, it.discovery_job_name, it.discovery_intent, it.discovery_reason,
      it.discovery_excerpt, ...(it.tags || []), ...(it.signal_reasons || []),
    ].join(" ").toLowerCase().includes(needle);
  });

  const counts = { all: base.length, pending: 0, chatting: 0, quoted: 0, won: 0, lost: 0 };
  for (const it of base) {
    if (SALES_STAGE_GROUPS.pending.has(it.stage)) counts.pending++;
    else if (SALES_STAGE_GROUPS.chatting.has(it.stage)) counts.chatting++;
    else if (SALES_STAGE_GROUPS.quoted.has(it.stage)) counts.quoted++;
    else if (SALES_STAGE_GROUPS.won.has(it.stage)) counts.won++;
    else if (SALES_STAGE_GROUPS.lost.has(it.stage)) counts.lost++;
  }

  return {
    counts,
    items: stageGroup ? base.filter((it) => salesLeadMatchesStage(it.stage, stageGroup)) : base,
  };
}

// Kept as alias for any external caller expecting the legacy helper signature.
function salesInbox(items, opts = {}) {
  return filterSalesLeads(items, opts);
}
