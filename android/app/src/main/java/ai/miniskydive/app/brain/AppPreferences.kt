package ai.miniskydive.app.brain

import android.content.Context
import android.content.SharedPreferences

data class AgentSettings(
    val llmBaseUrl: String = "https://api.openai.com/v1",
    val llmModel: String = "gpt-4o",
    val llmApiKey: String = "",
    val asrMode: String = "local", // "local" (bundled offline SenseVoice) | "remote" (OpenAI-compatible ASR)
    val asrEndpoint: String = "https://api.siliconflow.cn/v1/audio/transcriptions",
    val asrModel: String = "FunAudioLLM/SenseVoiceSmall",
    val asrApiKey: String = "",
    val earlyActionOnPartial: Boolean = true,
    val maxSteps: Int = 24,
)

class AppPreferences(context: Context) {
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences("miniskydive_prefs", Context.MODE_PRIVATE)

    fun load(): AgentSettings = AgentSettings(
        llmBaseUrl = prefs.getString("llm_base_url", "https://api.openai.com/v1") ?: "https://api.openai.com/v1",
        llmModel = prefs.getString("llm_model", "gpt-4o") ?: "gpt-4o",
        llmApiKey = prefs.getString("llm_api_key", "") ?: "",
        asrMode = prefs.getString("asr_mode", "local") ?: "local",
        asrEndpoint = prefs.getString("asr_endpoint", "https://api.siliconflow.cn/v1/audio/transcriptions")
            ?: "https://api.siliconflow.cn/v1/audio/transcriptions",
        asrModel = prefs.getString("asr_model", "FunAudioLLM/SenseVoiceSmall") ?: "FunAudioLLM/SenseVoiceSmall",
        asrApiKey = prefs.getString("asr_api_key", "") ?: "",
        earlyActionOnPartial = prefs.getBoolean("early_action_on_partial", true),
        maxSteps = prefs.getInt("max_steps", 24),
    )

    fun save(s: AgentSettings) {
        prefs.edit()
            .putString("llm_base_url", s.llmBaseUrl.trim().trimEnd('/'))
            .putString("llm_model", s.llmModel.trim())
            .putString("llm_api_key", s.llmApiKey.trim())
            .putString("asr_mode", s.asrMode.trim())
            .putString("asr_endpoint", s.asrEndpoint.trim())
            .putString("asr_model", s.asrModel.trim())
            .putString("asr_api_key", s.asrApiKey.trim())
            .putBoolean("early_action_on_partial", s.earlyActionOnPartial)
            .putInt("max_steps", s.maxSteps.coerceIn(2, 48))
            .apply()
    }
}
