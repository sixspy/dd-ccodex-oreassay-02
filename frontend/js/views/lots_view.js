window.OALots = {
  props: ["refreshKey"],
  data() { return { rows: [], readiness: {}, err: "", loading: false, filter: "" }; },
  computed: {
    filtered() {
      const q = this.filter.trim().toLowerCase();
      if (!q) return this.rows;
      return this.rows.filter((r) => JSON.stringify(r).toLowerCase().includes(q));
    }
  },
  watch: { refreshKey() { this.load(); } },
  async mounted() { await this.load(); },
  methods: {
    async load() {
      this.loading = true;
      try {
        this.rows = await OAApi.lots(); this.err = "";
        const results = await Promise.all(
          this.rows.map((r) => OAApi.settleReadiness(r.id).catch(() => null))
        );
        const m = {};
        results.forEach((r) => { if (r) m[r.lot_id] = r; });
        this.readiness = m;
      }
      catch (e) { this.err = e.message; }
      finally { this.loading = false; }
    },
    readinessOf(id) { return this.readiness[id]; },
    rowClass(row) {
      const s = row.status;
      if (s === "sealed" || s === "locked" || s === "posted" || s === "released") return "row-ok";
      if (s === "draft" || s === "open" || s === "running") return "row-warn";
      if (s === "rejected" || s === "voided") return "row-bad";
      return "";
    }
  },
  template: `
  <div class="view-lots">
    <div class="view-head">
      <h2 class="section-title">矿批台账</h2>
      <input class="filter-input" v-model="filter" placeholder="筛选关键字…" />
    </div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <p class="hint" v-if="loading">加载中…</p>
    <div class="table-wrap" v-else>
      <table class="data-table">
        <thead><tr><th>code</th><th>mine_name</th><th>ore_kind</th><th>gross_tonnes</th><th>status</th><th>交割前置联检</th></tr></thead>
        <tbody>
          <tr v-for="row in filtered" :key="row.id" :class="rowClass(row)">
            <td>{{ row.code }}</td><td>{{ row.mine_name }}</td><td>{{ row.ore_kind }}</td><td>{{ row.gross_tonnes }}</td><td>{{ row.status }}</td>
            <td>
              <span v-if="readinessOf(row.id)">
                {{ readinessOf(row.id).settle_ready ? "可交割" : readinessOf(row.id).blocked_reason }}
              </span>
              <span v-else>—</span>
            </td>
          </tr>
        </tbody>
      </table>
      <p class="foot" v-if="!filtered.length">暂无记录。</p>
      <p class="foot">共 {{ filtered.length }} 条 · 接口 /api/lots + /api/lots/{id}/settle-readiness</p>
    </div>
    <section class="panel help">
      <h3>业务提示</h3>
      <p>扣湿未锁定禁止回写交割吨：前置联检须扣湿 locked 且有正式品位证。</p>
      <p>交割回写后方可发运放行。</p>
    </section>
  </div>`
};

