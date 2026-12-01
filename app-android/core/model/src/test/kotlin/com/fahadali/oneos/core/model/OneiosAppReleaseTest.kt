package com.fahadali.oneos.core.model

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class OneiosAppReleaseTest {
    private val name = "OneOS-oneios-0.5.104-debug.apk"
    private val url = "https://github.com/YMGPwcca/OneiOS/releases/download/v0.1.55/$name"
    private fun json() = """{"tag_name":"v0.1.55","body":"versionCode **153**","assets":[
        {"name":"$name","size":1024,"browser_download_url":"$url"},
        {"name":"$name.sha256","browser_download_url":"$url.sha256"}]}"""

    @Test fun readsOnlyForkReleaseAndItsChecksum() {
        val r = OneiosAppRelease.parse(json())!!
        assertEquals(153, r.versionCode)
        assertEquals("0.5.104", r.versionName)
        val sha = "a".repeat(64)
        assertEquals(AppUpdate(153, "0.5.104", url, 1024L, sha), r.update("$sha  $name"))
        assertTrue(runCatching { r.update("$sha  other.apk") }.isFailure)
        assertTrue(runCatching { OneiosAppRelease.parse(json().replace("YMGPwcca", "akshaynexus")) }.isFailure)
        assertTrue(runCatching { OneiosAppRelease.parse(json().replace("**153**", "**0**")) }.isFailure)
        assertNull(OneiosAppRelease.parse("""{"tag_name":"v0.1.55","assets":[]}"""))
    }
}
