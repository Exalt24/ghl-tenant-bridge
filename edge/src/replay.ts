// The Workflow class. It imports the Workers runtime module, so only worker.ts imports this file; the steps live in replay_core.ts.
import { WorkflowEntrypoint, type WorkflowEvent, type WorkflowStep } from "cloudflare:workers";
import { NonRetryableError } from "cloudflare:workflows";
import type { Env, ReplayParams } from "./core.ts";
import { runReplay, type ReplayResult } from "./replay_core.ts";

export class ReplayWorkflow extends WorkflowEntrypoint<Env, ReplayParams> {
  async run(event: WorkflowEvent<ReplayParams>, step: WorkflowStep): Promise<ReplayResult> {
    return runReplay(this.env, event.payload.webhookId, step as never, NonRetryableError);
  }
}
