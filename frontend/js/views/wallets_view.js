window.WalletsView = {
  props: ["wallets", "txs", "negGuard"],
  emits: ["refresh"],
  data() {
    return { form: { code: "", wallet_id: "", kind: "deposit", amount: "", sleeve_id: "" }, err: "" };
  },
  computed: {
    guard() { return this.negGuard || { breached: false, negative_wallets: [] }; },
    negativeIds() { return new Set((this.guard.negative_wallets || []).map((w) => w.wallet_id)); },
  },
  methods: {
    async submit() {
      this.err = "";
      try {
        await BasisAPI.createWalletTx({
          code: this.form.code,
          wallet_id: Number(this.form.wallet_id),
          kind: this.form.kind,
          amount: Number(this.form.amount),
          sleeve_id: this.form.sleeve_id === "" ? null : Number(this.form.sleeve_id),
          tx_hash: "paper-" + Date.now(),
        });
        this.$emit("refresh");
      } catch (e) { this.err = e.message; }
    }
  },
  template: `
  <div>
    <div class="panel" v-if="guard.breached">
      <h3 class="neg-alert">负余额门禁告警</h3>
      <p class="err">检测到负余额钱包，链上出入金台账已失真：</p>
      <ul>
        <li v-for="w in guard.negative_wallets" :key="w.wallet_id">
          【负余额】{{ w.code }}（{{ w.title }}）当前余额 {{ w.balance }}
        </li>
      </ul>
    </div>
    <div class="panel">
      <h3>钱包台账</h3>
      <table>
        <thead><tr><th>编码</th><th>名称</th><th>类型</th><th>链</th><th>地址</th><th>余额</th><th>状态</th><th>门禁</th></tr></thead>
        <tbody>
          <tr v-for="r in wallets" :key="r.id">
            <td>{{ r.code }}</td><td>{{ r.title }}</td><td>{{ r.kind }}</td>
            <td>{{ r.chain }}</td><td>{{ r.address }}</td>
            <td><span :class="{ 'neg-balance': r.balance < 0 }">{{ r.balance }}</span></td>
            <td>{{ r.status }}</td>
            <td><span class="tag warn" v-if="negativeIds.has(r.id)">负余额拒写</span><span v-else>-</span></td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h3>记一笔出入金</h3>
      <div class="form-grid">
        <div><label>编码</label><input v-model="form.code" /></div>
        <div><label>钱包</label>
          <select v-model="form.wallet_id"><option value="">选择</option>
            <option v-for="w in wallets" :value="w.id">{{ w.code }}</option></select></div>
        <div><label>类型</label>
          <select v-model="form.kind"><option>deposit</option><option>withdraw</option><option>internal_transfer</option></select></div>
        <div><label>金额</label><input v-model="form.amount" /></div>
        <div><label>关联策略簿ID</label><input v-model="form.sleeve_id" /></div>
      </div>
      <p class="meta">出金超额（余额不足）将整笔拒写：正式流水零增、正式余额零改，拒写留审计。</p>
      <div class="row"><button class="btn" @click="submit">过账</button></div>
      <div class="err" v-if="err">拒写/错误：{{ err }}</div>
    </div>
    <div class="panel">
      <h3>出入金流水</h3>
      <table>
        <thead><tr><th>编码</th><th>钱包</th><th>类型</th><th>金额</th><th>哈希</th><th>状态</th></tr></thead>
        <tbody>
          <tr v-for="r in txs" :key="r.id">
            <td>{{ r.code }}</td><td>{{ r.wallet_id }}</td><td>{{ r.kind }}</td>
            <td>{{ r.amount }}</td><td>{{ r.tx_hash }}</td>
            <td><span class="tag" :class="r.status==='posted'?'ok':'warn'">{{ r.status }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`
};
