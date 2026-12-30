麻婆豆腐的销量高于回锅肉，可以先拿它和米饭组套餐。

<script>
const sales = {"麻婆豆腐": 12, "回锅肉": 7};
const [dish, setDish] = useState("麻婆豆腐");
</script>

<Select label="主菜" options={Object.keys(sales)} value={dish} onChange={setDish}/>

<Table columns={["菜品", "销量"]} rows={[{菜品: dish, 销量: sales[dish]}, {销量: 3, 菜品: "米饭"}]} totals={["销量"]} barColumn="销量"/>

<Text>当前主菜是{dish}，卖出 {sales[dish]} 份。</Text>

<Replies>
  <Reply label="做成套餐" text={`把${dish}和米饭做成套餐，算一下毛利。`}/>
  <Reply attach text="用我自己的点单数据再算一遍"/>
</Replies>
