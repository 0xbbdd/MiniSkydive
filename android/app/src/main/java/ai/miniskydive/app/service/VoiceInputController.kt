package ai.miniskydive.app.service

import ai.miniskydive.app.brain.AgentSettings
import ai.miniskydive.app.brain.LlmTransport
import ai.miniskydive.app.brain.LocalSpeechEngine
import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.roundToInt

class VoiceInputController(
    context: Context,
    private val settingsProvider: () -> AgentSettings,
    private val transport: LlmTransport,
    private val onSpeechStart: () -> Unit,
    private val onTranscript: (text: String, isPartial: Boolean) -> Unit,
    private val onStatusError: (String) -> Unit,
) {
    private val localSpeech = LocalSpeechEngine(context.applicationContext.assets)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var captureJob: Job? = null

    fun isListening(): Boolean = captureJob?.isActive == true

    fun prewarmAsync() {
        scope.launch {
            try {
                localSpeech.ensureInitialized()
            } catch (e: Throwable) {
                onStatusError("离线语音模型加载失败: ${e.message ?: "unknown"}")
            }
        }
    }

    @SuppressLint("MissingPermission")
    fun start() {
        if (isListening()) return
        captureJob = scope.launch {
            try {
                localSpeech.ensureInitialized()
                localSpeech.resetVad()
            } catch (e: Throwable) {
                onStatusError("离线语音引擎初始化异常: ${e.message ?: "unknown"}")
                return@launch
            }

            val sampleRate = 16000
            val minBuf = AudioRecord.getMinBufferSize(
                sampleRate,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT
            )
            if (minBuf <= 0) {
                onStatusError("麦克风初始化失败，请检查录音权限")
                return@launch
            }
            val recorder = try {
                AudioRecord(
                    MediaRecorder.AudioSource.VOICE_RECOGNITION,
                    sampleRate,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    (minBuf * 2).coerceAtLeast(sampleRate * 2)
                )
            } catch (e: Exception) {
                onStatusError("无法打开麦克风: ${e.message}")
                return@launch
            }

            if (recorder.state != AudioRecord.STATE_INITIALIZED) {
                recorder.release()
                onStatusError("麦克风未授权或被其他应用占用")
                return@launch
            }

            val shortWin = ShortArray(512)
            val floatWin = FloatArray(512)
            var prevSpeaking = false

            try {
                recorder.startRecording()
                while (isActive) {
                    var offset = 0
                    while (offset < 512 && isActive) {
                        val n = recorder.read(shortWin, offset, 512 - offset)
                        if (n <= 0) break
                        offset += n
                    }
                    if (offset < 512) continue

                    for (i in 0 until 512) {
                        floatWin[i] = shortWin[i] / 32768.0f
                    }

                    val (speaking, completedSegments) = localSpeech.feedWindow(floatWin)
                    if (speaking && !prevSpeaking) {
                        onSpeechStart()
                    }
                    prevSpeaking = speaking

                    for (seg in completedSegments) {
                        dispatchSegment(seg, sampleRate)
                    }
                }
            } finally {
                try {
                    recorder.stop()
                } catch (_: Exception) {
                }
                recorder.release()
            }
        }
    }

    private fun dispatchSegment(samples: FloatArray, sampleRate: Int) {
        scope.launch {
            val cfg = settingsProvider()
            try {
                val text = if (cfg.asrMode == "remote" && cfg.asrEndpoint.isNotBlank()) {
                    val pcm = floatsToPcm16Le(samples)
                    transport.transcribeWav(cfg, pcm, sampleRate)
                } else {
                    localSpeech.decodeFloatSamples(samples, sampleRate)
                }
                val cleaned = text.trim()
                if (cleaned.isNotEmpty()) {
                    onTranscript(cleaned, false)
                }
            } catch (e: Exception) {
                onStatusError("语音识别出错: ${(e.message ?: "unknown").take(90)}")
            }
        }
    }

    fun stop() {
        captureJob?.cancel()
        captureJob = null
    }

    fun release() {
        stop()
        localSpeech.close()
    }

    companion object {
        fun floatsToPcm16Le(samples: FloatArray): ByteArray {
            val buf = ByteBuffer.allocate(samples.size * 2).order(ByteOrder.LITTLE_ENDIAN)
            for (f in samples) {
                val s = (f.coerceIn(-1f, 1f) * 32767f).roundToInt().coerceIn(-32768, 32767).toShort()
                buf.putShort(s)
            }
            return buf.array()
        }
    }
}
