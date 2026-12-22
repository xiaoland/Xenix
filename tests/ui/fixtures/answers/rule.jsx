function Answer() {
  const [rule, choose] = useState(null);
  const options = ["按退款发生月","只看本月订单","自定义口径"];
  const effects = ["西区扣 2,000 元，南区扣 1,200 元。南区当月没有实收，净回款为负。",
    "旧单退款不计入。西区净回款多 2,000 元，南区净回款为 0 元。","请补充退款归属规则。"];
  return <Stack>
    <Choice label="旧订单在本月发生的退款，如何处理？" value={rule} options={options} onChange={choose}
      hints={["扣除本月发生的全部退款，包含旧订单。","仅扣本月订单截至月末发生的退款。","填写其他归属规则。"]}/>
    <Text>{rule ? effects[options.indexOf(rule)] : "两种口径都保留全部四个区域。"}</Text>
    {rule && (rule===options[2]
      ? <Draft prompt="写下你的退款规则" text="请按这个口径汇总 6 月净回款，并标明排名。"/>
      : <Draft text={rule+"。请汇总 6 月净回款，并标明排名。"}/>)}
  </Stack>;
}
