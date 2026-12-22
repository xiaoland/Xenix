function Answer() {
  const [changed, filter] = useState(false);
  const [name, select] = useState("东区");
  const data = [
    ["西区",32900,32900,"2 → 1","R11 退款 500 元发生在 7 月 1 日。6 月回款不变，东区回款减少使西区升至第一。"],
    ["东区",40750,29750,"1 → 2","R07 由 7,000 更正为 9,000 元，R10 补登退款 9,000 元。40,750 − 2,000 − 9,000 = 29,750 元。"],
    ["北区",22000,22000,"3","R19 发生在 7 月 2 日。本月净回款和排名都没有变化。"],
    ["南区",-1200,-900,"4","R12 为旧单退款，金额从 1,200 更正为 900 元。6 月没有实收，净回款为负。"]
  ];
  const visible = data.filter(r => !changed || r[1]!==r[2]);
  const current = visible.find(r => r[0]===name) || visible[0];
  return <Stack>
    <Row>
      <Button selected={!changed} onClick={() => filter(false)}>全部区域</Button>
      <Button selected={changed} onClick={() => filter(true)}>只看金额变化</Button>
    </Row>
    <Table columns={["区域","原净回款","更正后","变化（元）","排名"]}
      rows={visible.map(r => [r[0],r[1],r[2],r[2]-r[1],r[3]])}
      highlight={visible.indexOf(current)} onSelect={i => select(visible[i][0])}/>
    <Delta label={current[0]+"净回款变化"} value={current[2]-current[1]} unit="元"/>
    <Text>{current[4]}</Text>
    <Draft text={"请核对"+current[0]+"的退款记录。"}/>
  </Stack>;
}
