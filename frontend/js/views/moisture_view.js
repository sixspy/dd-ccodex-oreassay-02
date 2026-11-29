window.OAMoisture = {
  props: ["refreshKey"],
  data() {
    return {
      rows: [], shadows: [], notes: [], err: "", okMsg: "", loading: false, filter: "",
      noteForm: { lot_id: "", contention_key: "扣湿交割互斥", reject_reason: "" },
    };
  },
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
        const [rows, shadows, notes] = await Promise.all([
          OAApi.moisture(), OAApi.settleShadow(), OAApi.shiftNotes(),
        ]);
        this.rows = rows; this.shadows = shadows; this.notes = notes; this.err = "";
      }
      catch (e) { this.err = e.message; }
      finally { this.loading = false; }
    },
    shadowOf(cutId) { return this.shadows.filter((s) => s.moisture_cut_id === cutId); },
    async saveNote() {
      this.err = ""; this.okMsg = "";
      try {
        await OAApi.createShiftNote({
          lot_id: Number(this.noteForm.lot_id),
          contention_key: this.noteForm.contention_key,
          reject_reason: this.noteForm.reject_reason,
        });
        this.okMsg = "交班说明已登记（争用键 + 拒因）。";
        this.noteForm.reject_reason = "";
        await this.load();
      } catch (e) { this.err = e.message; }
    },
    async lock(row) {
      this.err = ""; this.okMsg = "";
      try {
        const r = await OAApi.lockMoisture(row.id);
        const n = (r.promoted_shadows || []).length;
        this.okMsg = `扣湿 ${r.code} 已锁定；原子升正影子交割吨 ${n} 条（正式增 ${r.official_delta}）。`;
        await this.load();
      } catch (e) { this.err = e.message; }
    },
    rowClass(row) {
      const s = row.status;
      if (s === "sealed" || s === "locked" || s === "posted" || s === "released") return "row-ok";
      if (s === "draft" || s === "open" || s === "running") return "row-warn";
      if (s === "rejected" || s === "voided") return "row-bad";
      return "";
    }
  },
  template: `
  <div class="view-moisture">
    <div class="view-head">
      <h2 class="section-title">扣湿台账</h2>
      <input class="filter-input" v-model="filter" placeholder="筛选关键字…" />
    </div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="msg ok" v-if="okMsg">{{ okMsg }}</div>
    <p class="hint" v-if="loading">加载中…</p>
    <div class="table-wrap" v-else>
      <table class="data-table">
        <thead><tr><th>code</th><th>lot_code</th><th>cut_pct</th><th>status</th><th>locked_at</th><th>锁定人</th><th>影子交割吨</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="row in filtered" :key="row.id" :class="rowClass(row)">
            <td>{{ row.code }}</td><td>{{ row.lot_code }}</td><td>{{ row.cut_pct }}</td><td>{{ row.status }}</td><td>{{ row.locked_at }}</td>
            <td>{{ row.locked_by || "—" }}</td>
            <td>{{ shadowOf(row.id).length }} 条</td>
            <td><button type="button" class="btn ghost" v-if="row.status === 'draft'" @click="lock(row)">锁定</button></td>
          </tr>
        </tbody>
      </table>
      <p class="foot" v-if="!filtered.length">暂无记录。</p>
      <p class="foot">共 {{ filtered.length }} 条 · 接口 /api/moisture</p>
    </div>
    <section class="panel">
      <h3>扣湿班交班说明册（只写争用键与拒因）</h3>
      <div class="form-grid">
        <div class="field"><label>矿批 ID</label><input v-model="noteForm.lot_id" placeholder="3" /></div>
        <div class="field"><label>争用键</label><input v-model="noteForm.contention_key" /></div>
        <div class="field"><label>拒因</label><input v-model="noteForm.reject_reason" placeholder="MC-FE-01 未锁" /></div>
      </div>
      <div class="actions"><button type="button" class="btn" @click="saveNote">登记交班</button></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>矿批</th><th>争用键</th><th>拒因</th><th>登记人</th><th>签字</th></tr></thead>
          <tbody>
            <tr v-for="n in notes" :key="n.id">
              <td>{{ n.lot_code }}</td><td>{{ n.contention_key }}</td><td>{{ n.reject_reason }}</td>
              <td>{{ n.actor }}</td><td>{{ n.sealed ? "已封存 · " + n.signed_by : "待签" }}</td>
            </tr>
          </tbody>
        </table>
        <p class="foot" v-if="!notes.length">暂无交班说明。</p>
      </div>
    </section>

    <section class="panel help">
      <h3>业务提示</h3>
      <p>扣湿未锁定禁止回写交割吨；锁定后与吨册双写联检，影子草案同事务原子升正。</p>
      <p>交班只写争用键与拒因；司磅长签字后口径不再改口。</p>
    </section>
  </div>`
};

