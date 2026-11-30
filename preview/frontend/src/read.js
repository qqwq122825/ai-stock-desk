// Reads are explicitly same-origin. This client deliberately has no trading or retry action.
async function read(path, signal) {
  const res = await fetch(path, {method:'GET', credentials:'same-origin', cache:'no-store', signal, headers:{Accept:'application/json'}})
  if (!res.ok) {
    const reason = res.status === 404 ? '记录不存在' : res.status === 503 ? '预览数据库暂不可用' : '读取失败'
    throw new Error(reason + '（HTTP ' + res.status + '）')
  }
  return res.json()
}
export async function candidates(signal) {
  const data = await read('/api/v1/candidates', signal)
  if (!Array.isArray(data.items)) throw new Error('候选池数据格式不正确')
  return data
}
export async function review(id, signal) {
  if (!Number.isSafeInteger(id) || id <= 0) throw new Error('会议编号不正确')
  const data = await read('/api/v1/reviews/' + id, signal)
  if (data.id !== id) throw new Error('审核详情与会议编号不一致')
  return data
}
