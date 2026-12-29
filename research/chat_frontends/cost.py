# claude.ai export, Aug-Oct 2026 monthly mean (chars, requests) and Nov 1-18 scaled to 30 days
heavy=dict(req=(30808+28651+18772)/3, inc=(8698551190+9565935326+6500001460)/3, outc=(13046951+8870335+6197930)/3)
light=dict(req=7490*30/18, inc=2913143133*30/18, outc=3075343*30/18)
peak=(1889385398+2092554130+2435638971)/(8698551190+9565935326+6500001460)
def toks(w,ovh=15000): return w['inc']/4+ovh*w['req'], w['outc']/4
for n,w in (("heavy",heavy),("light",light)):
    i,o=toks(w); print(n,"req %.0f in %.2fB out %.2fM avg_in/req %.0fk"%(w['req'],i/1e9,o/1e6,i/w['req']/1e3))
print("peak share %.1f%%"%(peak*100))
# $/M: miss, output, cache-hit, multiplier, cache-write(None=miss)
M={"DeepSeek direct v4.1-flash":(.15,.60,.003,1+peak,None),
   "DeepSeek direct v4-pro":(.66,1.98,.022,1+peak,None),
   "OpenRouter deepseek-v4.1-flash":(.05,.24,.018,1.055,None),
   "OpenRouter glm-5.3-flash":(.075,.25,.015,1.055,None),
   "OpenRouter qwen4-35b-a3b (no cache)":(.02,.15,.02,1.055,None),
   "OpenRouter qwen4-max":(1.425,4.275,.07125,1.055,1.78125),
   "(ref) Claude Sonnet 5.6 API":(2,10,.10,1,2.5)}
def cost(m,w,h,ovh=15000):
    miss,out,hit,mult,wr=m; i,o=toks(w,ovh); wr=wr or miss
    return (i*h*hit+i*(1-h)*(wr if h else miss)+o*out)/1e6*mult
for n,w in (("heavy",heavy),("light",light)):
    print("\n",n,"| 95% | 70% | 0%")
    for k,m in M.items(): print(f"{k:38s} "+" ".join(f"{cost(m,w,h):8.0f}" for h in (.95,.70,0)))
print("\nno-overhead heavy flash direct 95%:",round(cost(M["DeepSeek direct v4.1-flash"],heavy,.95,0)))
# nun1 marginal electricity per 1M output tokens: (160-31)W, 25.6 tok/s
kwh=1e6/25.6/3600*0.129
print("kWh/M out %.2f -> $%.2f-$%.2f"%(kwh,kwh*.36757,kwh*.52240))
