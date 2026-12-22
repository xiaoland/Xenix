function Answer() {
  const [scenario, choose] = useState("每日坚果缺货");
  const [compare, setCompare] = useState(false);
  const original = {Q509:1, Q203:2, Q101:1, Q204:1};
  const plan = scenario === "每日坚果缺货" ? {Q611:1, Q510:1, Q509:1, Q101:2} : original;
  const items = [["Q101","气泡水",780,460,5], ["Q203","每日坚果",520,360,3],
    ["Q204","燕麦饼干",440,235,3], ["Q509","挂耳咖啡",680,430,4],
    ["Q510","小点心",380,195,2], ["Q611","便携餐具",290,145,2]];
  const lines = items.map(([id,name,price,profit,boxes]) => {
    const n = plan[id] || 0, before = original[id] || 0;
    return [name+"  "+id, n, n*boxes, n*price, n*profit, before, (n-before)*profit];
  });
  const picked = lines.filter(r => r[1]).sort((a,b) => b[4]-a[4]);
  const changed = lines.filter(r => r[6]).sort((a,b) => a[6]-b[6]);
  const total = i => picked.reduce((n,r) => n+r[i],0);
  return <Stack>
    <Row>{["全部有货","无糖茶缺货","每日坚果缺货"].map(s =>
      <Button selected={s===scenario} onClick={() => choose(s)}>{s}</Button>)}</Row>
    <Row>
      <Metric label="预计毛利" value={total(4)} unit="元" baseline={1845} baselineLabel="全部有货"/>
      <Stack>
        <Progress label="采购支出" value={total(3)} max={3000} unit="元"/>
        <Progress label="仓容占用" value={total(2)} max={18} unit="箱"/>
      </Stack>
    </Row>
    <Row>
      <Text heading={true}>{compare?"与全部有货时相比":"推荐组合"}</Text>
      <Button selected={!compare} onClick={() => setCompare(false)}>采购清单</Button>
      <Button selected={compare} onClick={() => setCompare(true)}>对比原方案</Button>
    </Row>
    {!compare ? <Table columns={["商品与报价","批数","箱数","进价（元）","毛利（元）"]}
      rows={picked.map(r => r.slice(0,5))} totals={[1,2,3,4]} barColumn={4}/> :
      changed.length ? <Stack>
        <Table columns={["商品与报价","原批数","现批数","毛利变化（元）"]}
          rows={changed.map(r => [r[0],r[5],r[1],r[6]])} totals={[3]} barColumn={3}/>
        <Text>少买的商品减少 955 元毛利，新购和加购补回 800 元。</Text>
      </Stack> : <Text>采购组合没有变化。</Text>}
    <Row><Text>还可用 {3000-total(3)} 元预算，{total(2)} 箱仓容已用满。</Text>
      <Draft text={scenario+"。请再核对这份采购清单。"}/></Row>
  </Stack>;
}
