function Answer() {
  const [dish, setDish] = useState("麻婆豆腐");
  return <Stack>
    <Select label="主菜" options={["麻婆豆腐", "回锅肉"]} value={dish} onChange={setDish} />
    <Table columns={["菜品", "销量"]} rows={[{菜品: dish, 销量: 12}, {销量: 3, 菜品: "米饭"}]} totals={["销量"]} barColumn="销量" />
    <Replies>
      <Reply label="做成套餐" text={`把${dish}和米饭做成套餐，算一下毛利。`} />
      <Reply attach text="用我自己的点单数据再算一遍" />
    </Replies>
  </Stack>;
}
