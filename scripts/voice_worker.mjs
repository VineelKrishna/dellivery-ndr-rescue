// Deploy this file alone. No secrets or customer data are needed.
// Return a fixed prompt for each supported path. Never echo webhook parameters.
const prompts = new Map([
  ["/voice", "<Response><Say language=\"en-IN\">Hello. This is an automated call from Dellivery. Please reply in your delivery chat to arrange delivery. To stop automated contact, type STOP in the chat. Thank you.</Say><Hangup /></Response>"],
  ["/voice/hi", "<Response><Say language=\"hi-IN\">नमस्ते। यह डेलिवरी की स्वचालित कॉल है। डिलीवरी के लिए कृपया हमारी चैट में जवाब दें। स्वचालित संपर्क रोकने के लिए चैट में अंग्रेज़ी में स्टॉप लिखें। धन्यवाद।</Say><Hangup /></Response>"],
  ["/voice/hinglish", "<Response><Say language=\"hi-IN\">नमस्ते। ये डेलिवरी की ऑटोमेटेड कॉल है। डिलीवरी के लिए प्लीज़ चैट में रिप्लाई करें। ऑटोमेटेड कॉल और मैसेज बंद करने के लिए चैट में इंग्लिश में स्टॉप लिखें। थैंक यू।</Say><Hangup /></Response>"],
  ["/voice/ta", "<Response><Say language=\"ta-IN\">வணக்கம். இது டெல்லிவரியின் தானியங்கி அழைப்பு. விநியோகத்தை ஏற்பாடு செய்ய எங்கள் அரட்டையில் பதிலளிக்கவும். தானியங்கி தொடர்பை நிறுத்த அரட்டையில் ஆங்கிலத்தில் ஸ்டாப் என்று எழுதவும். நன்றி.</Say><Hangup /></Response>"],
]);

export default {
  fetch(request) {
    const instructions = prompts.get(new URL(request.url).pathname);
    if (!instructions) {
      return new Response(null, { status: 404 });
    }
    if (request.method !== "GET" && request.method !== "POST") {
      return new Response(null, { status: 405, headers: { Allow: "GET, POST" } });
    }
    return new Response(instructions, {
      headers: {
        "Content-Type": "application/xml; charset=utf-8",
        "Cache-Control": "no-store",
      },
    });
  },
};
