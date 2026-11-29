window.OADashboard = {
  props: ["refreshKey"],
  data() { return { d: null, board: null, err: "" }; },
  watch: { refreshKey() { this.load(); } },
  async mounted() { await this.load(); },
  methods: {
    async load() {
      try {
        const [d, board] = await Promise.all([OAApi.dashboard(), OAApi.settleBoard()]);
        this.d = d; this.board = board; this.err = "";
      } catch (e) { this.err = e.message; }
    },
    boardClass(b) {
      if (b.false_green) return "row-bad";
      if (b.green) return "row-ok";
      return "row-warn";
    },
    fmtTs(v) { return v ? new Date(v * 1000).toLocaleString() : "—"; }
  },
  template: `
  <div class="view-dashboard">
    <h2 class="section-title">化验交割总览</h2>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="msg err" v-if="board && board.false_green_lots">
      假绿告警：{{ board.false_green_lots }} 个矿批出现“扣湿未锁却已过账吨列”，不得计作齐套。
    </div>
    <div class="grid-cards" v-if="d">
      <div class="stat" v-for="(v,k) in statMap" :key="k"><div class="k">{{ k }}</div><div class="v">{{ v }}</div></div>
    </div>
    <div class="panel" v-if="board">
      <h3>扣湿锁定 × 交割吨同窗联检</h3>
      <p class="muted">
        三联签齐套 {{ board.green_lot_ids.length }} 批；假绿 {{ board.false_green_lots }} 批；
        未锁扣湿却有吨列 {{ board.unlocked_with_tonnes }} 批。
      </p>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>矿批</th><th>扣湿</th><th>过账行</th><th>三联签</th><th>判定</th></tr></thead>
          <tbody>
            <tr v-for="b in board.rows" :key="b.lot_id" :class="boardClass(b)">
              <td>{{ b.lot_code }}</td>
              <td>{{ b.moisture_locked ? "已锁" : "未锁" }}</td>
              <td>{{ b.settle_post.rows }}</td>
              <td>{{ b.triple_signed ? "齐" : "缺" }}</td>
              <td>{{ b.false_green ? "假绿" : (b.green ? "齐套绿" : b.blocked_reason) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    <div class="panel" v-if="d">
      <h3>业务骨架</h3>
      <p>{{ d.skeleton }}</p>
      <h3>H3 备择写路径</h3>
      <ul><li v-for="(h,i) in d.h3_candidates" :key="i">{{ h }}</li></ul>
      <h3>矿批状态分布</h3>
      <div class="grid-cards">
        <div class="stat" v-for="(v,k) in d.lots_by_status" :key="k">
          <div class="k">{{ k }}</div><div class="v">{{ v }}</div>
        </div>
      </div>
    </div>
  </div>`,
  computed: {
    statMap() {
      if (!this.d) return {};
      const d = this.d;
      return {
        "矿山": d.mines,
        "矿批": d.ore_lots,
        "已封样": d.samples_sealed,
        "待封样": d.samples_draft,
        "正式证": d.official_grade_certs,
        "扣湿锁定": d.moisture_locked,
        "交割回写": d.settle_posted,
        "影子草案": d.settle_shadow_drafts,
        "假绿批": d.settle_board ? d.settle_board.false_green_lots : 0,
        "发运放行": d.ship_released,
        "在检批次": d.assay_running,
        "开放退样": d.open_rejects,
        "化验台": d.lab_benches,
      };
    },
  },
};
