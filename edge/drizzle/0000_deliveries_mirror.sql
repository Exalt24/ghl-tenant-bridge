CREATE TABLE "deliveries_mirror" (
	"webhook_id" text PRIMARY KEY NOT NULL,
	"type" text NOT NULL,
	"location_id" text,
	"state" text NOT NULL,
	"attempts" integer NOT NULL,
	"received_at" timestamp with time zone NOT NULL,
	"next_at" timestamp with time zone NOT NULL,
	"last_error" text,
	"payload" jsonb NOT NULL,
	"exported_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "deliveries_mirror_state_check" CHECK ("deliveries_mirror"."state" IN ('pending', 'claimed', 'done', 'dead'))
);
--> statement-breakpoint
CREATE INDEX "deliveries_mirror_state_received" ON "deliveries_mirror" USING btree ("state","received_at");