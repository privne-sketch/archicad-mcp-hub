# The JavaScript bridge objects are looked up by name from the page.
-keepclassmembers class io.github.privne.archicadhub.** {
    @android.webkit.JavascriptInterface <methods>;
}
