function Answer() {
  const [rate, switchTo] = useState(true);
  const sales = [["天河店",86000,98900],["越秀店",76000,73720],["海珠店",67000,72360],["番禺店",50000,62000]];
  const ranked = sales.map(([shop,old,value]) => [shop,value-old,Math.round((value-old)*1000/old)/10])
    .sort((a,b) => b[rate?2:1] - a[rate?2:1]);
  const first = ranked[0];
  return <Stack>
    <Row>
      <Button selected={rate} onClick={() => switchTo(true)}>按增幅</Button>
      <Button selected={!rate} onClick={() => switchTo(false)}>按增收</Button>
    </Row>
    <Metric label={first[0]+"排名第一"} value={first[rate?2:1]} unit={rate?"%":"元"}/>
    <Text>{rate?"番禺店的销售额从 50,000 元增至 62,000 元，增幅最大。":"天河店的销售额从 86,000 元增至 98,900 元，增收最多。"}</Text>
    {ranked.slice(0,3).map(row => <Bar label={row[0]} value={row[rate?2:1]} unit={rate?"%":"元"} max={first[rate?2:1]}/>)}
    <Table columns={["门店","增收（元）","增幅（%）"]} rows={ranked} highlight={0}/>
    <Draft text={"帮我分析"+first[0]+"增长的原因。"}/>
  </Stack>;
}
