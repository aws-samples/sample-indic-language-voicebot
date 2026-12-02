// Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Microphone capture AudioWorklet.
 *
 * Runs on the audio rendering thread (replacing the deprecated ScriptProcessorNode), converts
 * the mic input to PCM16 and posts fixed-size chunks to the main thread as transferable
 * ArrayBuffers, ready to send as binary WebSocket frames.
 */
class CaptureProcessor extends AudioWorkletProcessor {
    constructor(options) {
        super();
        this.chunkSamples = options?.processorOptions?.chunkSamples ?? 512;
        this.buffer = new Int16Array(this.chunkSamples);
        this.offset = 0;
    }

    process(inputs) {
        const input = inputs[0]?.[0];
        if (input) {
            for (let i = 0; i < input.length; i++) {
                const s = Math.max(-1, Math.min(1, input[i]));
                this.buffer[this.offset++] = s < 0 ? s * 0x8000 : s * 0x7FFF;

                if (this.offset === this.chunkSamples) {
                    // Transfer ownership instead of copying, then start a new chunk.
                    this.port.postMessage(this.buffer.buffer, [this.buffer.buffer]);
                    this.buffer = new Int16Array(this.chunkSamples);
                    this.offset = 0;
                }
            }
        }
        return true; // Keep processor alive
    }
}

registerProcessor('capture-processor', CaptureProcessor);
