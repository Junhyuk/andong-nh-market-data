import {DurableObject} from "cloudflare:workers";
import {nextCheck,tick} from "./worker.mjs";
export {default} from "./worker.mjs";

// One timer coordinates this market's checks. Public reads use D1 directly.
export class MarketTimer extends DurableObject {
  async status(){
    return {next:await this.ctx.storage.getAlarm(),last:await this.ctx.storage.get("last")??null};
  }
  async start(){
    if(await this.ctx.storage.getAlarm()===null)await this.arm(Date.now()+3000);
    return this.status();
  }
  async arm(time){
    await this.ctx.storage.put("due",time);
    await this.ctx.storage.setAlarm(time);
  }
  async alarm(){
    const now=Date.now();
    const due=await this.ctx.storage.get("due")??now;
    // Re-arm first, even if the site or the workflow service is temporarily down.
    // Never replay yesterday's slot after a long interruption.
    await this.arm(nextCheck(now));
    const slot=Math.max(due,Math.floor(now/300000)*300000);
    let result;
    try{
      result=await tick(slot,this.env);
    }catch(error){
      console.error("Market timer failed",error.message);
      result="failed";
    }
    await this.ctx.storage.put("last",{at:now,result});
    if(result==="done" || result==="verified")await this.arm(nextCheck(now,true));
    console.log("Market timer",result);
  }
}
