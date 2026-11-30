import {ref, shallowRef} from 'vue'

// Avoid a slow earlier request overwriting a refresh or an unmounted row.
export function createReadResource() {
  const value = shallowRef(null), loading = ref(false), error = ref('')
  let version = 0, active
  function cancel() { version++; active?.abort(); active = null; loading.value = false }
  async function load(read, {clear=false}={}) {
    cancel()
    const current=version
    active=new AbortController()
    if (clear) value.value=null
    error.value=''; loading.value=true
    try {
      const data=await read(active.signal)
      if (current===version) value.value=data
    } catch (e) {
      if(current===version) error.value=e instanceof Error ? e.message : '请求未完成'
    } finally {
      if(current===version) {active=null;loading.value=false}
    }
  }
  return {value, loading, error, load, cancel}
}
