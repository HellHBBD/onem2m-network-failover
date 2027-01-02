"""Draw the PNG charts from the CSV files (needs matplotlib and Liberation Sans): charts.py [OUTPUT_FOLDER]"""
import csv
import sys
from pathlib import Path
import matplotlib; matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from statistics import median
from matplotlib import font_manager as fm
for x in Path('/usr/share/fonts/liberation').glob('LiberationSans-*.ttf'): fm.fontManager.addfont(x)
P=Path(__file__).resolve().parents[1]; O=Path(sys.argv[1]) if len(sys.argv)>1 else P/'charts'; O.mkdir(exist_ok=True)
rd=lambda n: list(csv.DictReader(open(P/'data'/n)))
INK,SUB,GRID='#191919','#666666','#e6e6e6'; POL,NOT,PA,PB='#257de0','#f47230','#00b894','#6a4ce2'
plt.rcParams.update({'font.family':'Liberation Sans','font.size':13,'text.color':INK,'axes.labelcolor':SUB,'xtick.color':SUB,'ytick.color':INK,'axes.edgecolor':GRID,
 'axes.spines.top':False,'axes.spines.right':False,'axes.spines.left':False})
def save(f,name,note):
    f.text(0.01,0.012,note,fontsize=10,color=SUB); f.savefig(O/f'{name}.png',dpi=160); plt.close(f)
def head(f,t,s): f.text(0.01,0.955,t,fontsize=18,weight='bold'); f.text(0.01,0.905,s,fontsize=12.5,color=SUB)
leg=lambda f,items: f.legend(handles=[Line2D([],[],marker='o',ls='',ms=9,color=c,label=l) for c,l in items],loc='upper right',bbox_to_anchor=(0.99,0.985),frameon=False,ncol=2,fontsize=12)
T=rd('e1-per-trial.csv')
f,ax=plt.subplots(3,1,figsize=(12.8,7.2),sharex=True); f.subplots_adjust(left=.17,right=.98,top=.85,bottom=.13,hspace=.35)
for a,(k,l) in zip(ax,[('acquisition_ms','Acquisition'),('detection_ms','Fault detection'),('fault_to_confirmation_ms','Fault to confirmation')]):
    for y,(m,c) in enumerate([('notification',NOT),('polling',POL)]):
        v=[int(t[k]) for t in T if t['condition']==m]
        a.scatter(v,[y+((i%5)-2)*.07 for i in range(len(v))],s=70,color=c,edgecolor='white',linewidth=1.2,zorder=3)
        r=max(v)<2300; a.annotate(f'median {median(v):,.1f} ms',((max(v)+35) if r else (min(v)-35),y),va='center',ha='left' if r else 'right',fontsize=12)
    a.set_yticks([0,1],['Notification','Polling']); a.set_ylim(-.5,1.5); a.set_title(l,loc='left',fontsize=13,weight='bold'); a.grid(axis='x',color=GRID,lw=1); a.set_axisbelow(True); a.tick_params(length=0)
ax[-1].set_xlim(0,3000); ax[-1].set_xlabel('milliseconds')
head(f,'Notification reported faults about 0.8 s sooner in this setup','E1, one dot per trial, 20 trials per mode'); leg(f,[(POL,'Polling'),(NOT,'Notification')])
save(f,'e1-latency','Source: data/e1-per-trial.csv. Polls fell 673–919 ms after each sample because both 1 s timers start with the run; another phase would give another gap.')
H={r['http_class']:r for r in rd('e1-http-by-class.csv')}
order=[('peer_readiness','Peer health checks'),('telemetry_publication','Telemetry publication'),('polling_retrieval','Polling retrieval'),('notification_delivery','Notification delivery'),('authoritative_retrieval','Authoritative retrieval'),('command_ack_state','Command, ACK, State'),('audit_alarm','Audit and alarm'),('fault_injection','Fault injection')]
f,a=plt.subplots(figsize=(12.8,7.2)); f.subplots_adjust(left=.2,right=.96,top=.85,bottom=.12)
for i,(k,l) in enumerate(order):
    for d,(m,c) in zip((-.19,.19),(('polling',POL),('notification',NOT))):
        v=float(H[k][m+'_per_trial']); a.barh(i+d,v,.34,color=c,zorder=3); a.text(v+1.2,i+d,f'{v:.0f}',va='center',fontsize=11.5)
a.set_yticks(range(len(order)),[l for _,l in order]); a.invert_yaxis(); a.grid(axis='x',color=GRID,lw=1); a.set_axisbelow(True); a.tick_params(length=0); a.set_xlabel('HTTP requests per 60 s trial'); a.set_xlim(0,135)
head(f,'Notification sent 60 more HTTP requests per trial (315 vs 255)','E1, identical in all 20 trials of each mode; 122 health checks are common to both'); leg(f,[(POL,'Polling'),(NOT,'Notification')])
save(f,'e1-http','Source: data/e1-http-by-class.csv. Counts requests, not bytes. Setup, reset and Dashboard traffic excluded.')
D=rd('e1-paired-differences.csv'); f,a=plt.subplots(figsize=(12.8,7.2)); f.subplots_adjust(left=.08,right=.97,top=.85,bottom=.13)
v=[int(r['fault_to_confirmation_ms']) for r in D]; a.bar(range(20),v,.5,color=NOT,zorder=3); a.set_xticks(range(20),[r['pair_id'] for r in D],fontsize=11); a.axhline(0,color=SUB,lw=1); a.set_ylim(-1000,0)
m=sum(v)/20; a.axhline(m,color=SUB,lw=1.5,ls=(0,(6,4)),zorder=4); a.text(19.6,-960,f'Dashed line: mean {m:.1f} ms'.replace('-','−'),ha='right',fontsize=12)
a.grid(axis='y',color=GRID,lw=1); a.set_axisbelow(True); a.tick_params(length=0); a.set_ylabel('Notification − Polling (ms)')
head(f,'Notification was faster in all 20 pairs','E1, fault-to-confirmation difference per pair; order alternated, 10 pairs each way')
save(f,'e1-paired-differences','Source: data/e1-paired-differences.csv. Descriptive only; the pairs share one fixed polling phase, so they do not sample other phases.')
L=rd('e2-e3-telemetry-timeline.csv'); SW=rd('e2-e3-per-switch.csv')
import json
f,ax=plt.subplots(2,1,figsize=(12.8,7.2),sharex=True,gridspec_kw={'height_ratios':[10,5]}); f.subplots_adjust(left=.07,right=.98,top=.83,bottom=.13,hspace=.38)
for a,e,t,ops in ((ax[0],'E2','E2: bidirectional, 10 runs',[(0,'Fault A'),(15,'Recover A'),(30,'Fault B'),(45,'Recover B')]),(ax[1],'E3','E3: BLOCKED recovery, 5 runs',[(0,'Fault both'),(20,'Recover B')])):
    ids=sorted({r['trial_id'] for r in L if r['experiment']==e})
    for y,i in enumerate(ids):
        for r in L:
            if r['experiment']==e and r['trial_id']==i: a.scatter(int(r['ms_after_admission'])/1000,y,s=26,marker='s',color=PA if r['active_path']=='A' else PB,zorder=3,linewidth=0)
    if e=='E3':
        ds={t['trial_id']:t for t in json.load(open(P/'e3/dataset.json'))['trials']}
        from datetime import datetime
        for y,i in enumerate(ids):
            x=[(datetime.fromisoformat(q['timestamp'].replace('Z','+00:00')).timestamp()*1000-ds[i]['admitted_at_ms'])/1000 for q in ds[i]['controller_events']['items'] if q['type']=='ALARM' and 'persistently abnormal' in q['message']]
            a.scatter(x[0],y-.0,marker='D',s=60,color=INK,edgecolor='white',zorder=5)
    a.set_yticks(range(len(ids)),ids,fontsize=10); a.set_ylim(len(ids)-.4,-.6); a.tick_params(length=0); a.set_title(t,loc='left',fontsize=13,weight='bold',pad=22)
    for x,l in ops: a.axvline(x,color=SUB,lw=1,zorder=1); a.text(x+.2,-.75,l,fontsize=11,color=SUB,va='bottom')
ax[1].set_xlabel('seconds after admission'); ax[1].set_xlim(-.5,60.5)
head(f,'All 15 supplementary runs switched as expected, with no failback','Active path reported by the Device, one mark per telemetry sample')
f.legend(handles=[Line2D([],[],marker='s',ls='',ms=9,color=PA,label='A active'),Line2D([],[],marker='s',ls='',ms=9,color=PB,label='B active'),Line2D([],[],marker='D',ls='',ms=8,color=INK,label='BLOCKED alarm')],loc='upper right',bbox_to_anchor=(.99,.985),frameon=False,ncol=3,fontsize=12)
save(f,'e2-e3-timelines','Source: data/e2-e3-telemetry-timeline.csv, e2/dataset.json, e3/dataset.json.')
