// Refresh only a visible view. Callers pass bounded read-only GET functions, never a POST.
export const READ_CHECK_MS = 10 * 60 * 1000
export function startReadRecovery({refresh,eligible,visibility=document,clock=Date.now,
                                    schedule=setInterval,unschedule=clearInterval}){
  let last=clock(),busy=false,disposed=false
  const check=async()=>{
    const now=clock()
    if(disposed || busy || visibility.hidden || !eligible() || now-last<READ_CHECK_MS) return
    busy=true;last=now
    try{await refresh()}finally{busy=false}
  }
  const timer=schedule(check,READ_CHECK_MS)
  visibility.addEventListener('visibilitychange',check)
  return ()=>{disposed=true;unschedule(timer);visibility.removeEventListener('visibilitychange',check)}
}
