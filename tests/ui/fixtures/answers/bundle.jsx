function Answer() {
  const [condition, select] = useState("每日坚果缺货");
  const names = ["全部有货", "无糖茶缺货", "每日坚果缺货"];
  const kits = [["甲套","无糖茶、每日坚果",2920,4765], ["乙套","气泡水、每日坚果",2940,4785],
    ["丙套","无糖茶、饼干",2870,4560], ["丁套","咖啡",3150,5500]];
  const offers = kits.map(([name,items,cost,sales]) => {
    const missing = condition.replace("缺货","");
    return [name,items,cost,sales-cost,cost>3000?"超出预算":items.includes(missing)?"含"+missing:""];
  });
  const available = offers.filter(r => !r[4]);
  const profit = Math.max(...available.map(r => r[3]));
  const winners = available.filter(r => r[3]===profit);
  return <Stack>
    <Row>{names.map(n => <Button selected={condition===n} onClick={() => select(n)}>{n}</Button>)}</Row>
    <Row>
      <Metric label="推荐组合" value={winners.map(r => r[0]).join("、")}
        detail={winners.length>1?"两套并列，任选一套":winners[0][1]}/>
      <Metric label="预计毛利" value={profit} unit="元" baseline={1845} baselineLabel="全部有货"/>
    </Row>
    <Disclosure label="对比四套报价">
      <Table columns={["组合","商品","进价（元）","毛利（元）","能否采购"]}
        rows={offers.map(r => [...r.slice(0,4), r[4] || (r[3]===profit?"推荐":"可采购")])}
        highlight={offers.indexOf(winners[0])}/>
    </Disclosure>
    <Draft text={condition+"。请按当前推荐组合试算运费。"}/>
  </Stack>;
}
