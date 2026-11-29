window.OASettle = {
  props: ["refreshKey"],
  data() {
    return {
      rows: [], shadows: [], board: null, readiness: null, rejects: [],
      err: "", okMsg: "", loading: false, filter: "",
      form: { code: "", lot_id: "", grade_cert_id: "", moisture_cut_id: "" },
    };
  },
  computed: {
    filtered() {
      const q = this.filter.trim().toLowerCase();
      if (!q) return this.rows;
      return this.rows.filter((r) => JSON.stringify(r).toLowerCase().includes(q));
    },
    boardByLot() {
      const m = {};
      (this.board ? this.board.rows : []).forEach((r) => { m[r.lot_id] = r; });
      return m;
    },
    postedRows() { return this.rows.filter((r) => r.status === "posted"); },
    shadowRows() { return this.shadows; },
  },
  watch: { refreshKey() { this.load(); } },
  async mounted() { await this.load(); },
  methods: {
    async load() {
      this.loading = true;
      try {
        const [rows, shadows, board, rejects] = await Promise.all([
          OAApi.settle(), OAApi.settleShadow(), OAApi.settleBoard(), OAApi.settleRejections(),
        ]);
        this.rows = rows; this.shadows = shadows; this.board = board; this.rejects = rejects.rows || [];
        this.err = "";
      } catch (e) { this.err = e.message; }
      finally { this.loading = false; }
    },
    async checkReadiness() {
      if (!this.form.lot_id) return;
      try { this.readiness = await OAApi.settleReadiness(this.form.lot_id); }
      catch (e) { this.readiness = null; this.err = e.message; }
    },
    async postOfficial() {
      this.err = ""; this.okMsg = "";
      try {
        const r = await OAApi.postSettle({
          code: this.form.code, lot_id: Number(this.form.lot_id),
          grade_cert_id: Number(this.form.grade_cert_id), moisture_cut_id: Number(this.form.moisture_cut_id),
        });
        this.okMsg = `正式交割吨已过账：${r.code}（干吨 ${r.dry_tonnes.toFixed(2)}）`;
        await this.load();
      } catch (e) { this.err = e.message; }
    },
    async draftShadow() {
      this.err = ""; this.okMsg = "";
      try {
        const r = await OAApi.draftShadowSettle({
          code: this.form.code, lot_id: Number(this.form.lot_id),
          grade_cert_id: Number(this.form.grade_cert_id), moisture_cut_id: Number(this.form.moisture_cut_id),
        });
        this.okMsg = `已落影子交割吨草案：${r.code}（正式吨区零改）`;
        await this.load();
      } catch (e) { this.err = e.message; }
    },
    boardClass(row) {
      if (row.false_green) return "row-bad";
      if (row.green) return "row-ok";
      return "row-warn";
    },
    rowClass(row) {
      const s = row.status;
      if (s === "posted" || s === "released") return "row-ok";
      if (s === "draft") return "row-warn";
      if (s === "void") return "row-bad";
      return "";
    },
    fmtTs(v) { return v ? new Date(v * 1000).toLocaleString() : "—"; },
  },
  template: `
  <div class="view-settle">
    <div class="view-head">
      <h2 class="section-title">交割吨台账</h2>
      <input class="filter-input" v-model="filter" placeholder="筛选关键字…" />
    </div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="msg ok" v-if="okMsg">{{ okMsg }}</div>

    <section class="panel">
      <h3>交割回写 · 扣湿未锁定禁止回写交割吨</h3>
      <div class="form-grid">
        <div class="field"><label>交割单号</label><input v-model="form.code" placeholder="ST-..." /></div>
        <div class="field"><label>矿批 ID</label><input v-model="form.lot_id" @blur="checkReadiness" placeholder="3" /></div>
        <div class="field"><label>品位证 ID</label><input v-model="form.grade_cert_id" placeholder="2" /></div>
        <div class="field"><label>扣湿单 ID</label><input v-model="form.moisture_cut_id" placeholder="1" /></div>
      </div>
      <div class="actions">
        <button type="button" class="btn" @click="postOfficial">正式回写（甲）</button>
        <button type="button" class="btn ghost" @click="draftShadow">落影子草案（乙）</button>
        <button type="button" class="btn ghost" @click="load">刷新</button>
      </div>
      <div class="msg err" v-if="readiness && !readiness.settle_ready">
        前置联检未过：{{ readiness.blocked_reason }}
      </div>
      <div class="msg ok" v-if="readiness && readiness.settle_ready">
        前置联检通过：扣湿 {{ readiness.moisture_lock_code }} 已锁；正式证 {{ readiness.official_cert_code }}
      </div>
      <p class="muted">甲路径：指定扣湿未锁定 → 整笔拒写，正式吨册零增。乙路径：未锁意图只落影子草案，锁定后原子升正。禁第三路部分过账。</p>
    </section>

    <section class="panel" v-if="board">
      <h3>扣湿锁定态 × 交割吨过账列 同窗联检（三联签）</h3>
      <p class="muted">假绿告警 {{ board.false_green_lots }} 批；未锁扣湿却有吨列 {{ board.unlocked_with_tonnes }} 批。</p>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>矿批</th><th>扣湿锁定</th><th>锁定人/时间</th><th>过账行</th><th>过账人/时间</th><th>审计留痕</th><th>判定</th></tr></thead>
          <tbody>
            <tr v-for="b in board.rows" :key="b.lot_id" :class="boardClass(b)">
              <td>{{ b.lot_code }}</td>
              <td>{{ b.moisture_locked ? "已锁 " + b.moisture_lock.code : "未锁" }}</td>
              <td>{{ b.moisture_lock.locked_by || "—" }} / {{ fmtTs(b.moisture_lock.locked_at) }}</td>
              <td>{{ b.settle_post.rows }}</td>
              <td>{{ b.settle_post.posted_by || "—" }} / {{ fmtTs(b.settle_post.posted_at) }}</td>
              <td>{{ b.audit_links.length }}</td>
              <td>{{ b.false_green ? "假绿：未锁有吨列" : (b.triple_signed ? "三联签齐套" : b.blocked_reason) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="panel">
      <h3>正式交割吨</h3>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>code</th><th>lot_code</th><th>扣湿号</th><th>扣湿态</th><th>dry_tonnes</th><th>payable_cu_t</th><th>status</th></tr></thead>
          <tbody>
            <tr v-for="row in filtered" :key="row.id" :class="rowClass(row)">
              <td>{{ row.code }}</td><td>{{ row.lot_code }}</td><td>{{ row.moisture_code }}</td>
              <td>{{ row.moisture_status }}</td><td>{{ row.dry_tonnes }}</td><td>{{ row.payable_cu_t }}</td>
              <td>{{ row.status }}</td>
            </tr>
          </tbody>
        </table>
        <p class="foot" v-if="!filtered.length">暂无记录。</p>
        <p class="foot">共 {{ filtered.length }} 条 · 接口 /api/settle</p>
      </div>
    </section>

    <section class="panel">
      <h3>影子交割吨草案（乙路径）</h3>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>code</th><th>lot_code</th><th>扣湿号</th><th>dry_tonnes</th><th>state</th></tr></thead>
          <tbody>
            <tr v-for="row in shadowRows" :key="row.id" :class="rowClass(row)">
              <td>{{ row.code }}</td><td>{{ row.lot_code }}</td><td>{{ row.moisture_code }}</td>
              <td>{{ row.dry_tonnes }}</td><td>{{ row.status }}</td>
            </tr>
          </tbody>
        </table>
        <p class="foot" v-if="!shadowRows.length">暂无影子草案。</p>
      </div>
    </section>

    <section class="panel">
      <h3>拒写对照（扣湿号 × 吨位列）</h3>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>时间</th><th>操作人</th><th>单号</th><th>拒因</th></tr></thead>
          <tbody>
            <tr v-for="r in rejects" :key="r.code">
              <td>{{ fmtTs(r.created_at) }}</td><td>{{ r.actor }}</td><td>{{ r.target }}</td><td>{{ r.detail }}</td>
            </tr>
          </tbody>
        </table>
        <p class="foot" v-if="!rejects.length">暂无拒写记录。</p>
      </div>
    </section>
  </div>`
};
