window.HistoryView = {
  props: ["events"],
  computed: {
    kindLabel() {
      return {
        ticket: "委托",
        fill: "成交",
        funding: "费率",
        settle: "结算",
        liq: "强平",
        wallet_tx: "链上出入金",
      };
    },
  },
  template: `
  <div class="panel">
    <h3>业务时间线</h3>
    <p class="meta">仅收录正式 posted 流水；超额出金拒写零增，时间线同步零增。</p>
    <table>
      <thead><tr><th>类型</th><th>编码</th><th>状态</th><th>时间</th></tr></thead>
      <tbody>
        <tr v-for="(r,i) in events" :key="i">
          <td>{{ kindLabel[r.kind] || r.kind }}</td><td>{{ r.code }}</td><td>{{ r.status }}</td>
          <td>{{ r.created_at }}</td>
        </tr>
      </tbody>
    </table>
  </div>`
};
