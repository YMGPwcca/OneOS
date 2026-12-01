package com.fahadali.oneos.core.model

/**
 * APK update metadata from this fork's OneiOS release. Runtime discovery is separate;
 * never offer a parent APK merely because its version is higher.
 */
data class OneiosAppRelease(
    val versionName: String,
    val versionCode: Int,
    val assetName: String,
    val apk: String,
    val bytes: Long,
    val shaUrl: String,
) {
    fun update(checksum: String): AppUpdate {
        val sha = OneiosReleases.parseSha256(checksum, assetName)
            ?: error("invalid checksum for $assetName")
        return AppUpdate(versionCode, versionName, apk, bytes, sha)
    }

    companion object {
        const val REPO = "YMGPwcca/OneiOS"
        const val API = "https://api.github.com/repos/$REPO/releases/latest"
        private const val PREFIX = "https://github.com/$REPO/releases/download/"
        private val ASSET = Regex("^OneOS-oneios-([0-9]{1,3}(\\.[0-9]{1,3}){1,3})-debug\\.apk$")
        private val CODE = Regex("""versionCode\s+\*\*([0-9]+)\*\*""")

        /** A runtime-only release is not an APK update; malformed metadata fails closed. */
        fun parse(text: String): OneiosAppRelease? {
            val root = JsonRead.parse(text) as? Map<*, *> ?: error("release is not an object")
            val tag = root["tag_name"] as? String ?: error("release has no tag")
            require(OneiosReleases.validTag(tag)) { "invalid release tag" }
            val assets = (root["assets"] as? List<*>)?.mapNotNull { it as? Map<*, *> }
                ?: error("release has no assets")
            val candidates = assets.filter { (it["name"] as? String)?.let(ASSET::matches) == true }
            if (candidates.isEmpty()) return null
            require(candidates.size == 1) { "ambiguous OneOS APK" }
            val a = candidates.single()
            val name = a["name"] as String
            val version = ASSET.matchEntire(name)!!.groupValues[1]
            val code = CODE.findAll(root["body"] as? String ?: "").toList().singleOrNull()
                ?.groupValues?.get(1)?.toIntOrNull()?.takeIf { it > 0 }
                ?: error("release has no unique positive versionCode")
            val bytes = (a["size"] as? Long)?.takeIf { it in 1..AppUpdate.MAX_BYTES }
                ?: error("invalid APK size")
            val sums = assets.filter { it["name"] == "$name.sha256" }
            require(sums.size == 1) { "missing or ambiguous checksum" }
            fun url(asset: Map<*, *>, file: String): String {
                val expected = "$PREFIX$tag/$file"
                require(asset["browser_download_url"] == expected) { "not a file of $REPO release $tag" }
                return expected
            }
            return OneiosAppRelease(version, code, name, url(a, name), bytes, url(sums.single(), "$name.sha256"))
        }
    }
}
